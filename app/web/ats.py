"""Fill in any employer's application form the way a careful person would.

1. form.py reads what the page asks, whatever its controls are made of.
2. Each question is answered from your saved answers, then from your profile if it
   asks for exactly that, then by the AI, which has to point to the line of your
   info that proves its answer. The rest, and anything about who you are legally
   or personally, is asked once and remembered.
3. The page is read again after filling: new questions get answered, and boxes the
   site emptied or overwrote are filled again.
4. If the site refuses Next or Submit, its own words by each box are used to correct
   that answer. What cannot be corrected is asked.
5. Nothing is sent before you say so, unless --auto was given.
"""
from __future__ import annotations

import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field as dc_field, replace
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from playwright.sync_api import Error as PWError
from playwright.sync_api import Locator, Page

from app.about import yours
from app import watch
from app.answers import AnswerBook, key_for, norm
from app.facts import (FACT_QUESTIONS, MONTHS, about_someone_else, derive, detail, detail_asked, education_slot,
                       elsewhere, parse_date, pay_part, period, place, place_in, relocation, yes_no)
from app.history import job_answer, jobs, school, which_job
from app.human import HumanNeeded, interactive, pause_until_user_done
from app.profile import ProfileData
from app.web.autopilot import take_over
from app.web.confirm import CODE_WANTED, EMAIL_CODE, check_sent, new_success, page_text
from app.web.form import (CAPTCHA, Form, Item, alike, attach, choose_select_option,  # noqa: F401
                          fill, list_options, read_form)
from app.web.inspect import ai_find
from app.web.popups import COVER_JS, FORBIDDEN, dismiss_popups
from app.web.tabs import newest_page

log = logging.getLogger(__name__)

MAX_FORM_STEPS = 12
MAX_ROUNDS = 8            # fill, look again, fill what is new, ...
MAX_FILLS = 3             # a box the site keeps changing
MAX_REFUSALS = 2          # corrections of one answer before you are asked

# Button wording, compared with the whole text of the button.
SEND = re.compile(r"(review and )?(submit|send|finish|complete)( (my|your|the|this|job|now|and|finish|submit))*"
                  r"( application| form)?|apply( now| without saving)?|done")
GO_ON = re.compile(r"(save )?(and )?(next|continue|proceed)( (?!with\b)\w+){0,4}|review( (my|your))?( application)?|"
                   r"get started|(start|begin)( (my|your|the))? application|ok(ay)?")
# "Apply", "Easy Apply", "Apply for this job", but not "Apply with LinkedIn" or "How to apply".
APPLY_OPENER = re.compile(
    r"^\W*(?!.*\b(how|filters?|coupon|code|later|linked ?in|indeed|google|facebook|xing|seek|apple|whatsapp)\b)"
    r"((\w+[ -]){0,2}apply(\W+\w+){0,5}|i'?m interested|start (your |my |an )?application)\W*$", re.I)

# "Are you sure?", asked once more after Submit.
SURE = re.compile(r"\bsure\b|ready to|confirm|submit|\bsend|chang", re.I)
YES = re.compile(r"(yes|confirm|ok(ay)?|sure|i m sure)\b.*|(submit|send)\b.*")

ALREADY = re.compile(r"(?<!if )(you have|you've) already applied|already submitted an application", re.I)
LOGIN_WALL = re.compile(
    r"(sign|log) ?in to (continue|apply)|create an account to apply|sign up to apply|"
    r"please sign in to view this job|you must sign in", re.I)
BUSY = re.compile(r"(loading|uploading|analy[sz]ing|parsing|processing|reading|saving|submitting)( [\w']+){0,6} ?"
                  r"(\.\.\.|\u2026)|(loading|uploading|processing|saving|submitting|please wait)\.?", re.I)
TROUBLE = re.compile(r"error|required|invalid|missing|\bmust\b|\bfix\b|problem|wrong|fail|unable|could ?n.t|can ?n.t|"
                     r"cannot|could not|try again|incorrect|incomplete|not (a )?(valid|complete)", re.I)
COMPLAINT = re.compile(TROUBLE.pattern + r"|please|enter|select|choose|provide|include|at least|at most|only|"
                       r"format|fill|digits|empty|blank", re.I)

# ---------------------------------------------------------------------- #
# Single tick-boxes. A statement about yourself is never ticked by these.

CONSENT = re.compile(r"\bagree|consent|\bterms\b|privacy (policy|notice|statement)|i confirm|acknowledge|certify|"
                     r"i have read|i understand")
MARKETING = re.compile(r"newsletter|marketing|promot|job alert|updates?\b|spam|communications?|\bnews\b|\bsms\b|"
                       r"text messages?|(future|other|similar) (job |career )?(opportunit|position|role|opening)|"
                       r"talent (pool|community|network)|contact me about|keep (me|my)\b")
ATTESTATION = re.compile(r"citizen|residen|authori[sz]|sponsor|visa|clearance|crim|felony|convict|gpa|"
                         r"graduat|veteran|disab|18 years|previously|enrolled")

# The right answer depends on where the job is ("the country you are applying
# in"), so it is saved per company: a US answer must not reach a Canadian form.
PLACE_DEPENDENT = re.compile(
    r"country (in which|where|you)|(country|location) (of|for) (this |the )?(job|role|position)|"
    r"this (role|position|location|country)")

# Words that only mean something together with their heading, so they are saved with it.
NEEDS_HEADING = re.compile(r"((start|end|from|to|day|month|year|date|mm|dd|yyyy|type|level|other|name|title|details?|description|"
                           r"explanation|number|comments?|please|specify|explain|if|yes|no|so|of) ?)+")

PER_YEAR = {"hour": 2080, "day": 260, "week": 52, "month": 12, "year": 1}      # 40 hours a week, 52 weeks


@dataclass
class ApplyResult:
    submitted: bool = False
    confirmation: str = ""
    dry_run: bool = True
    declined: bool = False
    uploaded: bool = False
    steps: int = 0
    filled: list[str] = dc_field(default_factory=list)
    kinds: set[str] = dc_field(default_factory=set)     # email, first_name, ...
    skipped: list[str] = dc_field(default_factory=list)
    notes: list[str] = dc_field(default_factory=list)


@dataclass
class Try:
    """What has been done about one question of this page."""
    value: object = None
    source: str = ""
    shown: str = ""              # what the page showed once it was filled in
    line: str = ""               # how it is listed for you
    fills: int = 0
    redo: bool = False
    left: bool = False           # nothing more to do here: yours, or rightly empty
    need: str = ""               # a fact you have not given yet
    refused: str = ""            # the site's words about the last answer
    fixes: int = 0
    no: list[str] = dc_field(default_factory=list)      # what the site did not take


def salary_for(value: str, asked: str) -> str:
    """Your pay, per whatever period this box asks for."""
    found = re.search(r"(\d+(?:\.\d+)?)\s*(k\b)?", value.replace(",", ""), re.I)
    if not found:
        return value
    amount = float(found.group(1)) * (1000 if found.group(2) else 1)
    mine, theirs = period(value) or ("year" if amount >= 10000 else ""), period(asked)
    if not mine or not theirs or mine == theirs:
        return value
    return str(round(amount * PER_YEAR[mine] / PER_YEAR[theirs]))


def _saved_as(item: Item, company: str) -> str:
    """The question as you would recognise it later: "Reference: Email" is not "Email"."""
    question, section = item.question, item.box.get("section", "")
    vague = len(norm(question).split()) < 4 and not education_slot(question, "")
    if section and (item.box.get("twins") or vague and elsewhere(section) or NEEDS_HEADING.fullmatch(norm(question))):
        question = f"{section}: {question}"
    if company and PLACE_DEPENDENT.search(norm(question)):
        return f"{question} (job at {company})"
    return question


def _whole_date(item: Item) -> Item | None:
    """The question behind one of three boxes: "Month" under "Earliest start date"."""
    above, _, title = item.box.get("section", "").rpartition(" > ")
    if re.fullmatch(r"month|day|year|mm|dd|yyyy", norm(item.question)) and re.search(
            r"date|when|birth|start|end\b|from\b|\bto\b|availab|graduat|since|until", norm(title)):
        return Item("text", title, dict(item.box, section=above, id="", name="", twins=False), item.required)
    return None


def _choices(item: Item) -> list[str] | None:
    if item.kind == "checkbox":
        return ["Yes", "No"]
    return ([item.box["blank"]] if item.box.get("blank") else []) + item.options if item.options else None


def _file_kind(item: Item) -> str:
    def named(text: str) -> str:
        for kind, words in (("autofill", r"auto ?fill|\bparse|pre ?fill"), ("transcript", "transcript"),
                            ("resume", r"resume|\bcv\b|curriculum"), ("cover", r"cover ?letter"),
                            ("other", r"portfolio|photo|picture|headshot|avatar|writing|reference|other|additional|sample|"
                                      r"certificat")):
            if re.search(words, norm(text)):
                return kind
        return ""

    return named(f"{item.question} {item.box['name']} {item.box['id']}") or named(item.box["section"]) or "unknown"


# ---------------------------------------------------------------------- #
# Comparing two looks at the page


def _state(form: Form) -> tuple:
    return (form.url, [(i.key, i.box["current"]) for i in form.items + form.files],
            [(b["text"], b["off"]) for b in form.buttons], form.heads)


def _busy(form: Form) -> bool:
    return any(BUSY.fullmatch(w) for w in form.words)


def _moved(was: Form, now: Form) -> bool:
    """Another page of the form, or the same one that would not go on?"""
    old, new = ({i.key: i.box["current"] for i in f.items + f.files} for f in (was, now))
    if old:
        return sum(new.get(k) == v for k, v in old.items()) * 2 < len(old)
    return bool(new) or now.url != was.url or now.words != was.words


def _complaints(was: Form | None, now: Form, known: frozenset | set = frozenset()) -> tuple[dict[str, str], list[str]]:
    """What the site objects to: {question: its words}, and what it says in general.
    Only words that are new since `was` count, or `known` complaints still there."""
    old = {i.key: i.box for i in was.items + was.files} if was else {}
    everything, said, near = now.items + now.files, {}, set()

    def fresh(lines: list[str], before: list[str]) -> list[str]:
        more = Counter(lines) - Counter(before)
        return [t for t in dict.fromkeys(lines) if t in more or t in known]

    for item in everything:
        box, before = item.box, old.get(item.key)
        near.update(box["around"])
        new = [t for t in fresh(box["around"], before["around"] if before else box["around"]) if t in known or t in box["red"] or COMPLAINT.search(t)]
        if new or box["invalid"] and not (before and before["invalid"]):
            said[item.key] = " ".join(new) or box["bad"] or "it is marked as wrong"
    rest = []
    for line in now.alerts if was is None else [w for w in fresh(now.words, was.words) if w not in near]:
        if len(line) < 4 or BUSY.fullmatch(line):
            continue
        names = [(name, i) for i in everything for name in (norm(i.question), norm(i.box["section"].split(" > ")[-1]) if " > " in i.box["section"] else "")
                 if len(name) > 2 and f" {name} " in f" {norm(line)} "]
        if names:
            longest = max(len(n) for n, _ in names)
            for name, item in names:
                if len(name) == longest:
                    said.setdefault(item.key, line)
        else:
            rest.append(line)
    if not said:                             # the browser itself refuses, with a bubble
        said = {i.key: i.box["bad"] for i in everything if i.box["bad"]}
    return said, rest


def _form_errors(page: Page, before: Form | None = None, known: frozenset | set = frozenset(), now: Form | None = None) -> list[str]:
    """What the form is complaining about, if it is still there."""
    now = now or read_form(page)
    if not (now.items or now.files) or before and _moved(before, now):
        return []
    said, rest = _complaints(before, now, known)
    names = {i.key: i.label for i in now.items + now.files}
    return [f"{names[k]}: {text}"[:200] for k, text in said.items()][:6] + [t[:200] for t in rest if t in now.reds or TROUBLE.search(t)][:3]


def _is_application(result: ApplyResult) -> bool:
    """Enough of an application on the page that a button could be Send."""
    return result.uploaded or ("email" in result.kinds and
                               bool(result.kinds & {"first_name", "last_name", "full_name"}))


def way_on(form: Form) -> tuple[dict | None, bool]:
    """The button that goes on from here, and whether it sends the application."""
    best: tuple = ()
    most = max((b["holds"] for b in form.buttons), default=0)
    for button in form.buttons:
        text = norm(button["text"])
        sends = bool(SEND.fullmatch(text))
        if button["junk"] or button["off"] or not (sends or GO_ON.fullmatch(text)):
            continue
        # The one below the questions, not the "Apply" at the top of the advert or the
        # "Send" of a chat window.
        rank = (button["after"] > 0, button["holds"] * 2 >= most, sends, button["same"], button["after"],
                text.startswith(("submit", "send")))
        if not best or rank >= best[0]:
            best = rank, button, sends
    return (best[1], best[2]) if best else (None, False)


# ---------------------------------------------------------------------- #


CAPTCHA_JS = """() => {
    // Only a challenge the person can actually see counts. Most forms load
    // an invisible reCAPTCHA script, which needs nothing from anyone.
    const shown = el => {
        const r = el.getBoundingClientRect(), st = getComputedStyle(el);
        return r.width > 40 && r.height > 40 && st.visibility !== 'hidden' &&
               st.display !== 'none' && st.opacity !== '0' &&
               r.bottom > 0 && r.right > 0;
    };
    // A box the person has already ticked stays on screen; its answer
    // field being filled in is how we know they have done it.
    const done = el => {
        for (let n = el, i = 0; n && i < 4; n = n.parentElement, i++) {
            const answer = n.querySelector('[name$="captcha-response"], [name="cf-turnstile-response"]');
            if (answer) return !!answer.value;
        }
        return false;
    };
    return [...document.querySelectorAll(
        'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], ' +
        'iframe[src*="challenges.cloudflare"], iframe[src*="captcha-delivery"], ' +
        'iframe[src*="funcaptcha"], iframe[src*="arkoselabs"], #px-captcha, .geetest_holder, ' +
        '.g-recaptcha, .h-captcha, .cf-turnstile')]
        .some(el => shown(el) && !done(el) && !/size=invisible/.test(el.src || '') &&
                    el.getAttribute('data-size') !== 'invisible' &&
                    !el.closest('.grecaptcha-badge'));
}"""


def _captcha(page: Page, alone: bool = False) -> bool:
    """A check you can see. `alone`: the page shows nothing else. Cloudflare seals its box
    then, so CAPTCHA_JS does not find it."""
    for frame in page.frames:
        try:
            if frame != page.main_frame and CAPTCHA.search(frame.url):
                box = frame.frame_element().bounding_box() if alone and "challenges.cloudflare" in frame.url else None
                if box and min(box["width"], box["height"]) > 40:
                    return True
            elif frame.evaluate(CAPTCHA_JS):
                return True
        except PWError:
            continue
    return False


def _apply_opener(page: Page) -> Locator | None:
    """The Apply button of an advert. After one was pressed: what it brought up (a menu
    with the real "Apply now" in it), not the same button again."""
    for frame in page.frames:
        for role in ("button", "link", "menuitem"):
            try:
                found = frame.get_by_role(role, name=APPLY_OPENER)
                for i in range(min(found.count(), 4)):
                    if found.nth(i).is_visible() and (found.nth(i).get_attribute("type") or "") != "submit" \
                            and found.nth(i).get_attribute("data-ja-seen") is None:
                        return found.nth(i)
            except PWError:
                continue
    return None


def site_script(url: str) -> type | None:
    """The script made for this job site, if there is one."""
    from app.web.lever import Lever, on_lever        # it builds on this file
    return Lever if on_lever(url) else None


class _Application:
    """One application, page by page. A site's own script replaces how it is read and filled."""

    def __init__(self, page: Page, profile: ProfileData, resume_pdf: str, dry_run: bool, confirm_submit, assistant,
                 before_send, book: AnswerBook | None, company: str, transcript: Path | None, skip_account: bool = False) -> None:
        self.given_args = (profile, resume_pdf, dry_run, confirm_submit, assistant, before_send, book, company, transcript, skip_account)
        self.page, self.profile, self.resume_pdf, self.dry_run = page, profile, resume_pdf, dry_run
        self.confirm_submit, self.assistant, self.before_send = confirm_submit, assistant, before_send
        self.book, self.company, self.transcript, self.skip_account = book, company, transcript, skip_account
        self.result = ApplyResult(dry_run=dry_run)
        if not profile.education_md.strip():
            self.profile = profile = replace(profile, education_md=school(getattr(assistant, "candidate", "")))
        # No location in your info: use the one in your resume, and say that it is a guess.
        self.jobs, self.added = jobs(getattr(assistant, "candidate", "") or profile.raw_md), 0
        self.guessed = "" if profile.get_value("location") else place_in(getattr(assistant, "candidate", ""))
        if self.guessed:
            self.profile = replace(profile, contact={**profile.contact, "location": self.guessed})
        self.tabs = set(page.context.pages) - {page}
        self.tries: dict[str, Try] = {}              # of the page being filled in
        self.lists: dict[str, list[str]] = {}        # what its lists offer
        self.given: dict[str, float] = {}            # file boxes that got their file, and on which load of the page
        self.missing_files: list[str] = []
        self.uploaded_at = 0.0
        self.opened = 0
        self.offers: set[str] = set()                # the Apply buttons seen so far
        self.helped = False                          # the AI worked the page once
        self.pressed_send = 0
        self.objections: set[str] = set()            # complaints seen so far
        self.says: list[str] = []                    # the last ones about nothing in particular
        self.alerts: list[str] = []                  # what the browser's own pop-ups said
        self.sending = self.opening = False
        self.unfolded: set[str] = set()              # closed sections that were opened

    def run(self) -> ApplyResult:
        context = self.page.context
        context.on("dialog", self.native_box)
        try:
            return self.pages()
        finally:
            watch.picture(self.page, "end")
            context.remove_listener("dialog", self.native_box)

    def native_box(self, box) -> None:
        """The browser's own pop-ups. A question only gets a yes while opening the form or sending."""
        text = " ".join(box.message.split())
        log.info("The browser says (%s): %s", box.type, text[:160])
        if box.type == "alert":
            self.alerts.append(text)
        fine = box.type != "prompt" and (box.type != "confirm" or (self.opening or self.sending and not re.search("leav", text, re.I))
                                         and not re.search(r"discard|withdraw|delet", text, re.I))
        box.accept() if fine else box.dismiss()

    def pages(self) -> ApplyResult:
        for step in range(1, MAX_FORM_STEPS + 1):
            self.result.steps = step
            self.page = newest_page(self.page.context, self.tabs, self.page, wait=3.0)
            script = site_script(self.page.url)
            if script and not isinstance(self, script):
                log.info("Using the script made for %s.", script.__name__)
                return script(self.page, *self.given_args).pages()
            dismiss_popups(self.page, self.assistant, keep=self.leads_on)
            form = self.settle()
            if step == 1 and ALREADY.search(page_text(self.page)):
                raise HumanNeeded("already_applied", "The site says an application was already sent.")
            # A CAPTCHA with no form behind it is a wall. One inside a form can wait
            # until everything else is filled in.
            form = self.clear_walls(form, f"step {step}", captcha=self.small(form))
            if self.small(form) and not self.result.filled and self.opened < 2 and self.open_form(form):
                continue
            if self.one_page(form) == "done":
                return self.result
        raise self.stop("unknown_page", f"Form did not reach a submit button within {MAX_FORM_STEPS} steps ({self.page.url}).")

    def stop(self, reason: str, why: str) -> HumanNeeded:
        # Once the site has visibly refused it, it is known not to have been sent.
        return HumanNeeded("not_sent" if self.pressed_send else reason, why)

    # ---- looking -------------------------------------------------------
    def read(self) -> Form:
        return read_form(self.page)

    def fill(self, item: Item, value) -> str:
        return fill(item, value)

    def look(self) -> Form:
        self.page = newest_page(self.page.context, self.tabs, self.page)
        form = self.read()
        form.words += self.alerts
        for item in form.items:
            if item.kind == "list":
                item.options = self.lists.get(item.key)
            name = detail_asked(item.question, item.box["section"], self.company)
            if item.box["current"]:
                self.result.kinds.add(name)
            # Marked or not, nobody applies without a name and an address to reply to.
            item.required = (item.required or name in ("first_name", "last_name", "full_name", "email")
                             or bool(self.tries.get(item.key, Try()).refused))
        return form

    def settle(self, patience: float = 10.0) -> Form:
        """The page, once it has something to work with and has stopped changing."""
        start = since = time.monotonic()
        last = None
        while True:
            form, now = self.look(), time.monotonic()
            if _state(form) != last:
                last, since = _state(form), now
            size = len(form.items) + len(form.files)
            ready = size > 2 or way_on(form)[0] or _apply_opener(self.page)
            if now - start > patience or not _busy(form) and (
                    ready and (now - since > 0.3 or now - start > 3) or size and now - since > 2.5):
                watch.form(form)
                return form
            self.page.wait_for_timeout(350)

    def leads_on(self, label: str) -> bool:
        """Is this a button of the application itself, on a page of it without boxes? Or in
        the window that came up when we pressed Apply ("Apply Manually")?"""
        return bool(self.result.filled and (SEND.fullmatch(norm(label)) or GO_ON.fullmatch(norm(label))) or
                    self.opened and APPLY_OPENER.match(label))

    def after_press(self, was: Form, seconds: float) -> tuple[bool, Form]:
        """(did the page move on, what it shows now)."""
        end = time.monotonic() + seconds
        quiet = 0
        while True:
            self.page.wait_for_timeout(400)
            now = self.look()
            if _moved(was, now):
                now = self.settle()                  # some sites load the same page again, with errors
                return _moved(was, now), now
            fresh, rest = ({}, []) if _busy(now) else _complaints(was, now)
            old = _complaints(was, now, self.objections)[0]      # still there, or not looked at yet?
            quiet = quiet + 1 if fresh or rest or old else 0
            if quiet > (1 if fresh else 10) or time.monotonic() > end:
                return False, now

    # ---- walls ---------------------------------------------------------
    @staticmethod
    def small(form: Form) -> bool:
        return len(form.items) < 3 and not form.files

    def wall(self, form: Form, captcha: bool) -> str:
        if any(i.required and not i.box["current"] and EMAIL_CODE.search(i.question) for i in form.items):
            return "email_code"
        if form.password == "needed" or form.password and self.small(form):
            return "login_wall"
        if self.small(form) and (re.search(r"/(login|signin|sign-in|auth)\b", urlparse(self.page.url).path) or
                                 LOGIN_WALL.search(page_text(self.page)) and not way_on(form)[0]
                                 and not _apply_opener(self.page)):
            return "login_wall"
        alone = not (form.items or form.files or way_on(form)[0] or _apply_opener(self.page))
        return "captcha" if captcha and _captcha(self.page, alone) else ""

    def clear_walls(self, form: Form, where: str, captcha: bool = True) -> Form:
        """A CAPTCHA, an account or an emailed code is for the person. When they are there,
        wait for them and carry on; otherwise give up on this job."""
        for again in (False, True):
            reason = self.wall(form, captcha)
            if not reason:
                return form
            if again or not (self.dry_run and interactive()) or reason == "login_wall" and self.skip_account:
                raise HumanNeeded(reason, f"The application page requires an account/login: {self.page.url}"
                                  if reason == "login_wall" else f"{CODE_WANTED[0].upper()}{CODE_WANTED[1:]}: {self.page.url}"
                                  if reason == "email_code" else
                                  f"A CAPTCHA is present on {where} ({self.page.url}). CAPTCHAs are not bypassed - "
                                  "solve it manually in the browser and re-run, or apply manually.")
            what = {"captcha": "Solve the CAPTCHA", "email_code": "Type in the code it has emailed you"}.get(
                reason, "Log in or create the account")
            pause_until_user_done(f"{what} in the browser window, then carry on here.\n({self.page.url})")
            form = self.accept()
        return form

    def open_form(self, form: Form) -> bool:
        """An advert: press its Apply button and wait for the form."""
        self.opened += 1
        target, button = _apply_opener(self.page), way_on(form)[0]
        if form.items and button and GO_ON.fullmatch(norm(button["text"])):
            return False                             # a short first page, not an advert
        if target is None and button and norm(button["text"]) in ("apply", "apply now"):
            target = self.locate(button)
        if target is None and not form.items:
            target = ai_find(self.page, self.assistant, "open the job application form", FORBIDDEN)
        if target is None:
            return False
        log.info("Opening the application form.")
        try:
            handle = target.element_handle(timeout=5000)
            while (other := _apply_opener(self.page)) is not None:      # all that is there before the press
                self.offers.add(norm(other.inner_text(timeout=2000)))
                other.evaluate("e => e.setAttribute('data-ja-seen', '')", timeout=2000)
            handle.evaluate("e => e.setAttribute('data-ja-seen', '')")
            self.opening = True
            handle.click(timeout=5000)
            if not self.after_press(form, 8.0)[0] and _apply_opener(self.page) is None:
                self.opened = 9                      # that button does nothing
            else:
                self.arrive(form)
        except PWError:
            return False
        finally:
            self.opening = False
        return True

    def arrive(self, was: Form) -> None:
        """Some sites close their "Apply manually" window seconds before the form comes:
        wait for something new, not the advert behind it."""
        end = time.monotonic() + 8
        while time.monotonic() < end:
            now, other = self.look(), _apply_opener(self.page)
            try:
                fresh = other is not None and norm(other.inner_text(timeout=1000)) not in self.offers
            except PWError:                          # the page is just changing
                fresh = False
            if fresh or now.items or now.files or now.password or urlparse(now.url).path != urlparse(was.url).path:
                return
            self.page.wait_for_timeout(400)

    # ---- one page of the form -------------------------------------------
    def one_page(self, form: Form) -> str:
        """Fill in this page and press its button. "done", or "next" for another page."""
        self.tries, self.lists, self.given, self.uploaded_at = {}, {}, {}, 0.0
        self.alerts, self.unfolded = [], set()
        silent = 0
        for _ in range(MAX_ROUNDS):
            form = self.answer(form)
            if self.hand_over(form):                 # the person was at the page: look again
                form = self.accept()
                continue
            button, sends = way_on(form)
            if button is None:
                found = self.other_way(form)
                if found is None:
                    return "next"
                button, sends = found, True
            if sends:
                if not _is_application(self.result):
                    raise self.stop("unknown_page", f"No application form on {self.page.url} "
                                                    f"(only a '{button['text'][:40]}' button).")
                outcome = self.send(form, button)
                if outcome != "refused":
                    return outcome
                form = self.look()
                continue
            log.info("Step %d: advancing multi-step form (%s).", self.result.steps, button["text"])
            self.press(button)
            moved, now = self.after_press(form, 15.0)
            if moved:
                return "next"
            if not self.refused(form, now):
                silent += 1
                if silent > 1:
                    says = "; ".join(self.says)[:300]
                    self.ask_at_page(f"'{button['text']}' does not go on" + (f": {says}" if says else ""))
                    silent, now = 0, self.accept()
            form = now
        raise self.stop("unknown_page", f"The form on {self.page.url} does not go on.")

    def other_way(self, form: Form) -> dict | None:
        """No button with a usual wording. None = the AI changed the page, look again."""
        grey = next((b["text"] for b in form.buttons if b["off"] and SEND.fullmatch(norm(b["text"]))), "")
        if grey:
            self.page.wait_for_timeout(2500)
            if way_on(self.look())[0]:
                return way_on(self.look())[0]
            self.ask_at_page(f"The '{grey}' button stays grey. Something is still missing")
            self.accept()
            return None
        if self.result.filled:
            # Unusual wording or a styled <div>: let the AI look at the HTML. What it
            # finds still goes through the "send it?" check.
            found = ai_find(self.page, self.assistant, "send / finish this filled-in job application")
            if found is not None:
                return {"text": " ".join(found.inner_text().split()) or "submit", "_loc": found}
        if self.assistant is not None and not self.helped:
            self.helped = True
            self.page = take_over(self.page, self.assistant, self.resume_pdf, self.result)
            return None
        if self.result.filled or form.files:
            raise self.stop("unknown_page", f"Form is filled but no submit/continue button was found on {self.page.url}.")
        raise self.stop("unknown_page", f"No application form found on {self.page.url} (no fields, no submit button). "
                                        "The apply link may need manual handling.")

    def ask_at_page(self, problem: str) -> None:
        if not (self.dry_run and interactive()):
            raise self.stop("unknown_page", f"{problem} ({self.page.url}).")
        pause_until_user_done(f"{problem}. Sort it out in the browser window ({self.page.url}), then carry on here.")

    def locate(self, button: dict) -> Locator:
        return button.get("_loc") or button["_frame"].locator(f'[data-ja-f="{button["ref"]}"]').first

    def press(self, button: dict) -> None:
        """Press it once. A trial run comes first, so it never happens twice."""
        target = self.locate(button)
        watch.picture(self.page, f"before {button['text']}")
        watch.note("press", button=button["text"])

        def free() -> bool:
            try:
                target.click(timeout=3000, trial=True)
                return True
            except PWError:
                return False

        try:
            if not free():                           # a cookie bar or chat bubble on top of it
                target.evaluate(COVER_JS)
                dismiss_popups(self.page, self.assistant, keep=self.leads_on)
                if not free():                       # it cannot be closed: the keyboard still reaches the button
                    target.press("Enter", timeout=5000, no_wait_after=True)
                    return
            target.click(timeout=5000, no_wait_after=True)
        except PWError as exc:
            raise self.stop("unknown_page", f"Could not press '{button['text']}': {exc}") from exc

    # ---- answering ------------------------------------------------------
    def answer(self, form: Form) -> Form:
        """Fill in the page, look at it again, and go on until nothing changes."""
        rounds = 0
        while rounds < MAX_ROUNDS:
            self.upload(form)
            todo = [i for i in form.items if self.unfinished(i)]
            if not todo:
                # A site that reads the resume needs a moment, and may then overwrite boxes.
                waited = time.monotonic() - self.uploaded_at
                if not self.uploaded_at or waited > (25 if _busy(form) else 3.2):
                    if self.unfold(form) or self.add_job(form):
                        form = self.settle()
                        continue
                    return form
                self.page.wait_for_timeout(500)
                form = self.look()
                continue
            rounds += 1
            open_ = []
            for item in todo:
                rec = self.tries.setdefault(item.key, Try())
                if rec.fills and not rec.redo:                   # the site changed it back
                    done = self.put(item, rec, rec.value, rec.source)
                elif rec.refused and item.box["current"]:        # it was understood, but not accepted
                    rec.no.append(item.box["current"])
                    done = False
                else:
                    done = self.by_rule(item, rec)
                if not done:
                    open_.append(item)
            self.by_ai(open_)
            form = self.settle()
        return form

    def unfold(self, form: Form) -> bool:
        """Open the next closed section that has questions in it. Each one once: some
        forms close the last one when another opens."""
        section = next((s for s in form.closed if s["text"] not in self.unfolded), None)
        if section is None:
            return False
        self.unfolded.add(section["text"])
        log.info("Opening the section '%s'", section["text"][:60])
        self.press(section)
        return True

    def add_job(self, form: Form) -> bool:
        """Press "Add" under "Work Experience" until there is one entry for each of your jobs."""
        there = len({i.box["section"].split(" > ")[0] for i in form.items if which_job(i.box["section"]) >= 0})
        button = next((b for b in form.buttons if not b["off"] and which_job(b["head"]) >= 0 and
                       re.fullmatch(r"add( (another|more|new))?( (work |job |employment )?(experience|history|job|position|employer))?", norm(b["text"]))), None)
        if button is None or there >= len(self.jobs) or there < self.added:     # the last press brought nothing
            return False
        self.added = there + 1
        log.info("Adding job %d of %d from your resume", there + 1, len(self.jobs))
        self.press(button)
        return True

    def unfinished(self, item: Item) -> bool:
        rec = self.tries.get(item.key)
        if rec is None or rec.redo:
            return True
        if rec.left or not rec.fills or alike(item, rec.shown):
            return False
        if rec.fills >= MAX_FILLS:
            self.result.notes.append(f"the site turned '{rec.shown[:40]}' into '{item.box['current'][:40]}' ({item.label[:50]})")
            rec.shown = item.box["current"]
            return False
        return True

    def by_rule(self, item: Item, rec: Try) -> bool:
        """Answer it without the AI if what you wrote settles it. True = dealt with."""
        value, source = self.known(item, rec)
        if value is None and item.kind == "list" and item.options is None:
            item.options = self.lists[item.key] = list_options(item)
            value, source = self.known(item, rec)
        there = item.box["current"]
        if there and not rec.refused:                # the site filled it in already
            ways = value if isinstance(value, list) else [str(value)]
            if value is None or value is not False and (item.kind == "text" and any(alike(item, w) for w in ways) or
                                                        item.kind != "text" and choose_select_option([there], ways[0])):
                rec.left, rec.shown = True, there
                return True
        return value is not None and self.put(item, rec, value, source)

    def known(self, item: Item, rec: Try) -> tuple[object, str]:
        """(answer, where it comes from), or (None, "")."""
        question, section, plain = item.question, item.box["section"], norm(item.question)
        whole = _whole_date(item)
        if whole:
            value, source = self.known(whole, rec)
            day = parse_date(str(value[0] if isinstance(value, list) else value or ""))
            if day:
                unit = {"y": 0, "m": 1, "d": 2}[plain[0]]
                number, name = [str(day[unit]), "%02d" % day[unit]], [MONTHS[day[1] - 1].title()] if unit == 1 else []
                if item.box["limit"] in (1, 2) or re.search(r"\bmm\b", norm(item.box["hint"])):     # no room for "June"
                    return ["%02d" % day[unit], *number, *name], source
                return name + number, source
        saved = self.book.lookup(_saved_as(item, self.company), _choices(item)) if self.book else None
        if saved is not None:
            return saved, "your saved answer"
        value, sure = job_answer(question, section, self.jobs)
        if sure:
            return value, "from your resume"
        title = section.split(" > ")[-1]
        if detail_asked(title, section) == "salary":
            part = pay_part(question, self.profile.get_value("salary"), place(self.profile).get("country", ""))
            if part:
                return part, "salary"
        if plain in ("today s date", "date signed", "date of signature", "signature date") or plain == "date" and re.search(
                r"\bsign|certif|declar|acknowledg|attest", norm(section)):
            return time.strftime("%B %d, %Y"), "today"
        value, rec.need = derive(question, item.options, item.box["id"], self.profile, self.book, self.company)
        if value and not (item.kind == "text" and yes_no(value) == value and not re.search(r"\b(are|do|did|will|would|have|can) (you|there)\b", plain)):
            return value, "from your info"
        if rec.need:
            return None, ""
        agree = CONSENT.search(plain) and not ATTESTATION.search(plain)
        if item.kind == "checkbox":
            if MARKETING.search(plain) and not item.required:
                return False, "marketing box left empty"
            return (True, "consent") if agree else (None, "")
        if agree and item.required and item.options and len(item.options) == 1:
            return item.options[0], "consent"
        if not about_someone_else(question, section) and not elsewhere(section):
            for source in (self.profile.qa, self.profile.contact, self.profile.authorization):
                for key, text in source.items():
                    if norm(key) == plain:
                        return [text, yes_no(text) or text], "from your info"
        if item.kind != "multi" and not about_someone_else(question, section):
            move = relocation(question, self.profile)
            if move and (not item.options or choose_select_option(item.options, move)):
                return move, "relocation"
        name = detail_asked(question, section, self.company) if item.kind != "multi" else ""
        ways = detail(name, question, self.profile)
        if name == "salary" and ways:
            ways = [salary_for(ways[0], f"{question} {item.box['hint']} {item.box['name']}")]
        if name == "relocation" and ways:
            ways.append(yes_no(ways[0]) or ways[0])
        if self.guessed and name in ("location", "state", "country"):
            name = "guessed from your resume - check this"
        return (ways, name) if ways else (None, "")

    def by_ai(self, items: list[Item]) -> None:
        """Whatever is not settled: the AI if it may, otherwise it is left for you."""
        questions, answers = [], {}
        for n, item in enumerate(items):
            rec, box = self.tries[item.key], item.box
            if self.assistant is None or rec.need or rec.fixes > MAX_REFUSALS:
                continue
            options = item.options if item.options and len(item.options) <= 80 else None     # a long list is searched
            asked = {"id": f"q{n}", "question": item.question, "section": box["section"], "hint": box["hint"],
                     "kind": "yes or no" if item.kind == "checkbox" else "several" if item.kind == "multi" or box["several"]
                     else "one" if options else "text",
                     "options": options, "required": item.required, "limit": box["limit"],
                     "was": rec.shown if rec.refused else "", "refused": rec.refused}
            questions.append({k: v for k, v in asked.items() if v or k == "required"})
        if questions:
            answers = self.assistant.answer(questions)
        mine = {norm(self.profile.get_value(n)) for n in ("email", "phone", "first_name", "last_name", "full_name")}
        for n, item in enumerate(items):
            rec, value = self.tries[item.key], answers.get(f"q{n}")
            before = rec.value, rec.source
            if value is not None and about_someone_else(item.question, item.box["section"]) and norm(str(value)) in mine:
                value = None
            if item.kind == "checkbox" and value is not None:
                value = yes_no(str(value)) == "Yes" or None
            source = "AI - check this"
            if f"q{n}" in getattr(self.assistant, "chosen", ()):
                source = "the AI's choice - check this"
                log.info("Nothing you wrote answers '%s', so the AI chose: %s", item.label, str(value)[:100])
            done = value is not None and self.put(item, rec, value, source)
            if not done and rec.refused and before[0] is not None:
                done = self.put(item, rec, *before)              # the same, written another way
            if not done:
                rec.left, rec.redo = True, False
                if not item.required:
                    self.result.skipped.append(f"{item.label} (optional, no answer)")

    def put(self, item: Item, rec: Try, value, source: str) -> bool:
        """Fill it in. False if the control does not take it."""
        rec.value, rec.source, rec.redo, rec.fills = value, source, False, rec.fills + 1
        if not item.at().count():                    # the page drew its boxes anew after the last answer
            again = next((i for i in self.read().items if i.key == item.key), None)
            if again is None:
                rec.fills = 0
                return True                          # it is gone; if it comes back, so do we
            item.box, item.options = again.box, again.options or item.options
        item.box.update(no=rec.no, again=rec.fills > 1 or bool(rec.refused))
        began = time.monotonic()
        about = {"question": item.question, "section": item.box["section"], "kind": item.kind, "answer": value, "source": source, "time": rec.fills}
        try:
            rec.shown = self.fill(item, value)
            watch.note("fill", **about, shows=rec.shown, seconds=round(time.monotonic() - began, 1))
        except (ValueError, PWError) as exc:
            watch.note("fill", **about, failed=str(exc)[:300], seconds=round(time.monotonic() - began, 1))
            log.warning("Could not fill in '%s': %s", item.label, " ".join(str(exc).split())[:160])
            if item.kind == "list" and item.options is not None:
                self.lists[item.key] = item.options
            rec.fills = 0
            return False
        item.box["current"] = rec.shown
        if value is False:
            self.result.skipped.append(f"{item.label} ({source})")
            return True
        if rec.line in self.result.filled:
            self.result.filled.remove(rec.line)
        rec.line = f"{item.label} = {rec.shown[:120 if source.startswith('AI') else 60]} [{source}]"
        self.result.filled.append(rec.line)
        return True

    def upload(self, form: Form) -> None:
        """Resume into the resume box only."""
        files = form.files
        kinds = [_file_kind(f) for f in files]
        main = "resume" if "resume" in kinds else "unknown" if "unknown" in kinds else "autofill"
        self.missing_files = []
        for n, (item, kind) in enumerate(zip(files, kinds)):
            if self.given.get(item.key) == item.box["born"] or item.box["current"]:
                continue                             # a page that was loaded afresh has lost its files
            what = "resume" if kind == main and (kind == "resume" or kinds.index(kind) == n) else kind
            path = self.resume_pdf if what == "resume" else ""
            refused = self.tries.get(item.key, Try()).refused
            needed = item.required and (refused or not re.search(r"if applicable|\boptional\b", item.question, re.I))
            if kind == "transcript" and needed and self.transcript and self.transcript.is_file():
                path = str(self.transcript)
            if not path:
                # The star of the resume box above can look like it belongs to the cover letter.
                if needed and (kind != "cover" or "*" in item.question or refused):
                    self.missing_files.append("a transcript PDF (add it on the My info page)" if kind == "transcript"
                                              else f"a file for '{item.label[:80]}'")
                continue
            self.given[item.key] = item.box["born"]
            try:
                attach(item, path)
            except PWError as exc:
                self.result.notes.append(f"upload failed on '{item.label[:60]}': {exc}")
                log.warning("Upload failed on '%s': %s", item.label[:60], exc)
                continue
            self.uploaded_at = time.monotonic()
            self.result.uploaded = self.result.uploaded or what == "resume"
            self.result.filled.append(f"{what} upload -> {item.label[:60]}")
            log.info("Uploaded the %s to '%s'", what, item.label[:60])

    # ---- the site says no -------------------------------------------------
    def refused(self, was: Form, now: Form) -> bool:
        """Note what the site objects to. False if it does not say which answer it is."""
        said, self.says = _complaints(was, now, self.objections)
        watch.picture(self.page, "refused")
        watch.note("refused", said=said, says=self.says)
        already = next((t for t in [*said.values(), *self.says] if ALREADY.search(t)), "")
        if already:
            raise HumanNeeded("already_applied", f"The site says: {already[:200]}")
        for key, text in said.items():
            log.info("The site refused an answer: %s", text[:160])
            self.given.pop(key, None)
            rec = self.tries.setdefault(key, Try())
            rec.refused, rec.fixes, rec.redo, rec.left = text[:300], rec.fixes + 1, True, False
            box = next(i.box for i in now.items + now.files if i.key == key)
            self.objections |= {t for t in [*box["around"], *now.words] if t in text}
        return bool(said)

    # ---- yours to answer ---------------------------------------------------
    def hand_over(self, form: Form) -> bool:
        """Ask you for what is still open: right now if you are here, else once in the
        app. True = you were at the page."""
        left = [i for i in form.items if i.required and (not i.box["current"] or self.tries.get(i.key, Try()).refused
                                                          and self.tries[i.key].left)]
        if self.book is not None:                        # asked in an earlier run, answered by now
            done = {key_for(_saved_as(i, self.company), _choices(i)) for i in form.items if i not in left and i.box["current"]}
            self.book.drop({q["key"] for q in self.book.pending()} & done)
        if not left and not self.missing_files:
            return False
        names = list(self.missing_files)
        if self.book is not None and any("transcript" in n for n in self.missing_files):
            self.book.ask("file:transcript", "A form needs your transcript. Add the PDF on the My info page.",
                          company=self.company)
        for item in left:
            rec, whole = self.tries.get(item.key, Try()), _whole_date(item)
            item = whole or item
            asked = _saved_as(item, self.company)
            said = f" (the site said: {rec.refused[:150]})" if rec.refused else ""
            if self.book is not None and rec.need:
                self.book.ask(f"fact:{rec.need}", FACT_QUESTIONS[rec.need], company=self.company)
            elif self.book is not None:
                self.book.ask(key_for(asked, _choices(item)), asked + said, item.options or _choices(item),
                              item.kind == "multi" or item.box["several"], self.company)
            names.append(FACT_QUESTIONS[rec.need] if rec.need else item.label + said)
        names = list(dict.fromkeys(names))
        watch.note("left open", names=names)
        if not (self.dry_run and interactive()):
            hers = [n for n in names if self.assistant is not None and not yours(n) and n not in self.missing_files
                    and n not in FACT_QUESTIONS.values()]
            mine = [n for n in names if n not in hers]
            raise self.stop("unknown_required_field", "\n     ".join(
                (["Answer these once in the app (My info tab), then press Start again:"] + [f"- {n}" for n in mine] if mine else []) +
                (["The AI had no answer for these. Press Start to try again, or choose 'Ask me before sending' and fill them in "
                  "in the browser window:"] + [f"- {n}" for n in hers] if hers else [])))
        pause_until_user_done("\nTHE FORM STILL NEEDS:\n  - " + "\n  - ".join(names) +
                              f"\nFill these in the browser window ({self.page.url}).")
        still = [i.label for i in self.look().items if i.required and not i.box["current"] and i.key in {x.key for x in left}]
        if still:
            raise self.stop("unknown_required_field", "Still empty: " + "; ".join(still))
        self.missing_files = []
        self.result.notes.append("required fields completed by hand")
        return True

    def accept(self) -> Form:
        """You were at the page, so what it shows now is right. Only what is new since
        then is still to be answered."""
        form = self.settle()
        for item in form.items:
            if item.key in self.tries or item.box["current"]:
                self.tries[item.key] = Try(left=True, shown=item.box["current"])
                item.required = item.required and not item.box["current"]
        self.given.update({f.key: f.box["born"] for f in form.files})
        return form

    # ---- sending ------------------------------------------------------------
    def asks_again(self, was: Form, before: str) -> dict | None:
        """After Submit, a window asks "are you sure?": its button that says yes."""
        now = self.look()
        if new_success(page_text(self.page), before) or not any(SURE.search(w) for w in now.words if w not in was.words):
            return None
        new = Counter(b["text"] for b in now.buttons) - Counter(b["text"] for b in was.buttons)
        return next((b for b in reversed(now.buttons) if b["text"] in new and YES.fullmatch(norm(b["text"]))), None)

    def send(self, form: Form, button: dict) -> str:
        """The "send it?" check, then Submit. "done", "refused" (what is wrong is noted)
        or "next" when another page of questions follows."""
        result, label = self.result, button["text"] or "submit"
        self.clear_walls(form, "before send")                    # the person's box to tick
        result.filled, result.skipped = list(dict.fromkeys(result.filled)), list(dict.fromkeys(result.skipped))
        lines = sorted(result.filled, key=lambda line: "[AI" not in line)          # those to check first
        print(f"\n{'DRY RUN ' if self.dry_run else ''}SUMMARY{f' (step {result.steps})' if result.steps > 1 else ''}\n"
              f"  Page: {self.page.url}\n  Resume uploaded: {result.uploaded}\n  Fields filled: {len(lines)}\n"
              + "\n".join(f"    + {line}" for line in lines[:40])
              + ("\n  Skipped: " + "; ".join(result.skipped[:8]) if result.skipped else "")
              + ("\n  Notes: " + "; ".join(result.notes[:5]) if result.notes else "")
              + f"\n  About to click: '{label}'\n")
        if self.dry_run:
            try:                                                 # show exactly what would be pressed
                self.locate(button).evaluate(
                    "el => { el.style.outline = '3px solid red'; el.style.outlineOffset = '2px'; }")
            except PWError:
                pass
            if not self.confirm_submit(f"Submit application on {self.page.url}?"):
                result.declined = True
                log.info("Dry run declined by user - not submitting.")
                return "done"
            form = self.accept()

        log.info("Clicking submit: '%s'", label)
        before_text, before_url = page_text(self.page), self.page.url
        tabs_before = set(self.page.context.pages) - {self.page}
        if self.before_send is not None:
            self.before_send()                                   # on record before it can possibly leave
        self.sending = True
        self.press(button)
        self.page.wait_for_load_state("domcontentloaded")
        self.page.wait_for_timeout(1500)
        again = self.asks_again(form, before_text)
        if again:
            log.info("It asks again: '%s'", again["text"][:60])
            self.press(again)
            self.page.wait_for_timeout(1500)
        self.sending = False
        if _captcha(self.page):
            self.clear_walls(Form(url=self.page.url, files=form.files), "after submit")
        goes_on: list[str] = []

        def errors(page: Page) -> list[str]:
            now = self.look()
            if _moved(form, now) and way_on(now)[0] and any(
                    i.required and not i.box["current"] for i in now.items + now.files):
                goes_on[:] = ["it is another page of the form"]
            return goes_on or _form_errors(page, form, self.objections, now)

        print("   Checking that it went through ...")
        verdict, seen = check_sent(self.page, before_text, before_url, tabs_before, errors, self.assistant)
        if goes_on:
            self.pressed_send += 1
            return "next"
        if verdict == "not_sent" and seen != CODE_WANTED and self.pressed_send < MAX_REFUSALS and self.refused(form, self.look()):
            self.pressed_send += 1
            return "refused"
        if verdict != "sent" and self.dry_run and interactive():
            # The person is here: let them fix what is wrong, then look again.
            pause_until_user_done(
                (f"Not sent: {seen}. " if seen else "I cannot tell whether it was sent. ")
                + "Fix anything the page asks for in the browser window, then carry on.")
            verdict, seen = check_sent(self.page, before_text, before_url, tabs_before, errors, self.assistant)
        if verdict == "not_sent":
            raise HumanNeeded("not_sent", f"Not sent: {seen}")
        result.submitted, result.confirmation = verdict == "sent", seen
        if not result.submitted:
            result.notes.append("I could not confirm it arrived - look for a confirmation "
                                "email before trying this job again")
        return "done"


def apply_to_job(
    page: Page,
    profile: ProfileData,
    resume_pdf: str,
    auto: bool,
    confirm_submit: Callable[[str], bool],
    assistant=None,
    before_send=None,
    book: AnswerBook | None = None,
    company: str = "",
    transcript: Path | None = None,
    skip_account: bool = False,
) -> ApplyResult:
    """Fill the application on `page` (which is already on the employer's site)."""
    return _Application(page, profile, resume_pdf, not auto, confirm_submit, assistant,
                        before_send, book, company, transcript, skip_account).run()
