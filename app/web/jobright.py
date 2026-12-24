"""Jobright.ai site driver.

Selectors below were written against the live site DOM (verified on the
public pages on 2026-12-19):

- Job URLs look like /jobs/info/<24-hex-id>; every job link on the site uses
  this pattern, so finding jobs is done by href, not brittle classes.
- Logged-out pages show "SIGN IN" / "JOIN NOW" in the header and
  __NEXT_DATA__ carries a `logined` boolean - both are used for login state.
- Job detail pages: the job title is the first <h1> in the main content; the
  company name appears in a heading of the form "Company · <time> ago"; the
  description sections run from the intro ("... is hiring a ...") up to the
  "H1B Sponsorship" section; an "APPLY NOW" button opens the employer/ATS
  site; an "Optimize my Resume" button opens Jobright's own resume tool.

Anything inside the logged-in app that could not be verified without an
account is written defensively: role/text-based selectors with several
fallbacks, and a debug dump (screenshot + HTML + a11y tree) whenever a
lookup fails so selectors can be refined quickly.
"""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import Error as PWError
from playwright.sync_api import Page, TimeoutError as PWTimeout

from app.config import Settings
from app.human import HumanNeeded, interactive, pause_until_user_done
from app.web.browser import BrowserSession
from app.web.inspect import ai_find
from app.web.popups import FORBIDDEN, dismiss_popups
from app.web.tabs import close_new, newest_page

log = logging.getLogger(__name__)

BASE_URL = "https://jobright.ai"
JOB_INFO_PATTERN = re.compile(r"/jobs/info/([0-9a-fA-F]{6,})")

ATS_URL_PATTERN = re.compile(
    r"https?://[^\s\"'<>]*(?:"
    r"greenhouse\.io|lever\.co|myworkdayjobs\.com|ashbyhq\.com|"
    r"smartrecruiters\.com|workable\.com|jobvite\.com|myworkday\.com|"
    r"icims\.com|taleo\.net|breezy\.hr|recruitee\.com|applytojob\.com|"
    r"bamboohr\.com|paylocity\.com|dayforcehcm\.com|eightfold\.ai|"
    r"gem\.com|ripplehire\.com|eightsleep|successfactors|oraclecloud\.com"
    r")",
    re.IGNORECASE,
)


@dataclass
class Job:
    job_id: str
    url: str
    title: str
    company: str
    description: str
    meta: dict[str, str] = field(default_factory=dict)

    def as_markdown(self) -> str:
        meta = "\n".join(f"- {k}: {v}" for k, v in self.meta.items() if v)
        return (
            f"# {self.title} @ {self.company}\n\n{meta}\n\n{self.description}"
        )


class JobrightDriver:
    """All direct interaction with jobright.ai lives here."""

    def __init__(self, session: BrowserSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self._page: Page | None = None
        self.assistant = None            # set by the agent for popup decisions
        self.ask = False                 # True when a person is there to help

    # ------------------------------------------------------------------ #
    @property
    def page(self) -> Page:
        if self._page is None or self._page.is_closed():
            # Reuse the empty tab the browser starts with.
            blank = [p for p in self.session.context.pages
                     if not p.is_closed() and p.url == "about:blank"]
            self._page = blank[0] if blank else self.session.new_page()
        return self._page

    def open_home(self) -> None:
        self.page.goto(BASE_URL, wait_until="domcontentloaded")

    def goto(self, url: str) -> None:
        """Open a Jobright page. Its "are you human" check is for the person."""
        self.page.goto(url, wait_until="domcontentloaded")
        for _ in range(15):                        # up to 30 seconds
            if "/_jr/security/challenge" not in self.page.url:
                return
            self.page.wait_for_timeout(2000)      # it often clears by itself
        pause_until_user_done(
            "Jobright is showing a security check. Complete it in the browser window.")
        self.page.goto(url, wait_until="domcontentloaded")
        if "/_jr/security/challenge" in self.page.url:
            raise HumanNeeded("captcha", "Jobright's security check is still showing.")

    # --- login --------------------------------------------------------- #
    def _login_state(self) -> dict:
        return self.page.evaluate(
            """() => {
                let logined = null;
                const nd = document.getElementById('__NEXT_DATA__');
                if (nd) {
                    try {
                        const data = JSON.parse(nd.textContent);
                        logined = (data && data.props && data.props.pageProps
                                   && typeof data.props.pageProps.logined === 'boolean')
                                  ? data.props.pageProps.logined : null;
                    } catch (e) {}
                }
                const text = (document.body && document.body.innerText) || '';
                const signedOut = text.includes('SIGN IN') && text.includes('JOIN NOW');
                return { logined, signedOut, hasBody: !!document.body };
            }"""
        )

    def is_logged_in(self) -> bool:
        try:
            state = self._login_state()
        except PWError:
            return False
        if not state.get("hasBody", True):
            return False
        if state["logined"] is True:
            return True
        if state["logined"] is False:
            return False
        return not state["signedOut"]

    def ensure_logged_in(self) -> None:
        """Reuse the persistent profile's session; if logged out, ask the
        user to log in manually in the visible window (never automates
        credentials)."""
        self.page.goto(BASE_URL, wait_until="domcontentloaded")
        for _ in range(12):                        # it shows who you are a moment after it opens
            if self.is_logged_in():
                log.info("Jobright session is active (persistent profile).")
                return
            self.page.wait_for_timeout(500)

        # Given by the app (typed in, or saved on request); never logged.
        email = os.environ.pop("JOBRIGHT_EMAIL", "")
        password = os.environ.pop("JOBRIGHT_PASSWORD", "")
        if email and password:
            if self._password_login(email, password):
                log.info("Logged in to Jobright with your email and password.")
                return
            print("Automatic login did not work (wrong password, a Google sign-in "
                  "account, or a human check). Finish logging in in the browser window.")

        if self.settings.headless or not interactive():
            self.session.dump_debug(self.page, "not-logged-in")
            raise HumanNeeded(
                "login_wall",
                "Jobright is not logged in. Start the app once WITHOUT "
                "--headless (HEADLESS=false) and log in manually; the "
                "session is then stored in the browser profile and reused.",
            )

        print("\n" + "=" * 70)
        print("JOBRIGHT LOGIN NEEDED")
        print("A Chromium window is open at jobright.ai.")
        print("Please log in manually (email code, Google, LinkedIn - whatever")
        print("you normally use). The session will be saved for future runs.")
        print("=" * 70 + "\n")

        deadline = time.monotonic() + self.settings.login_timeout
        last_nav = time.monotonic()
        while time.monotonic() < deadline:
            if self.is_logged_in():
                log.info("Login detected - continuing.")
                return
            try:
                self.page.wait_for_timeout(3000)
                # Periodically reload home so the SSR `logined` flag refreshes
                # even if the user stayed on an SPA onboarding screen.
                if time.monotonic() - last_nav > 20 or not self.page.url.startswith(BASE_URL):
                    self.page.goto(BASE_URL, wait_until="domcontentloaded")
                    last_nav = time.monotonic()
            except PWError:
                self.page.goto(BASE_URL, wait_until="domcontentloaded")
                last_nav = time.monotonic()
        raise HumanNeeded(
            "login_wall",
            f"Timed out after {self.settings.login_timeout}s waiting for you "
            "to log in to Jobright.",
        )

    def _password_login(self, email: str, password: str) -> bool:
        page = self.page
        try:
            dismiss_popups(page)
            secret = page.locator('input[type="password"]:visible').first
            if not secret.count():
                page.get_by_text(re.compile(r"^\s*sign ?in\s*$", re.I)).first.click(timeout=8000)
                secret.wait_for(timeout=10000)
            if "jobright.ai" not in page.url:
                return False               # never type a password anywhere else
            page.locator('input[type="email"]:visible, input[id*="email" i]:visible, '
                         'input[name*="email" i]:visible, input[placeholder*="email" i]:visible'
                         ).first.fill(email, timeout=5000)
            secret.fill(password, timeout=5000)
            secret.press("Enter")
            for _ in range(10):
                page.wait_for_timeout(2000)
                if not page.locator('input[type="password"]:visible').count():
                    page.goto(BASE_URL, wait_until="domcontentloaded")
                    return self.is_logged_in()
        except PWError as exc:
            log.info("Password login failed (%s).", type(exc).__name__)
        return False

    # --- job list ------------------------------------------------------ #
    def list_job_links(self, max_count: int = 30) -> list[str]:
        """Most-recent-first job links from the account's job feed.

        The logged-in home shows the personalized job list; job links are
        collected by the site-wide /jobs/info/ href pattern, in DOM order.
        """
        page = self.page
        page.wait_for_timeout(1500)
        dismiss_popups(page, self.assistant)

        def collect() -> list[str]:
            hrefs = page.evaluate(
                """() => {
                    const out = [];
                    for (const a of document.querySelectorAll('a[href*="/jobs/info/"]')) {
                        if (a.offsetParent !== null || a.getClientRects().length) {
                            out.push(a.getAttribute('href'));
                        }
                    }
                    return out;
                }"""
            )
            seen: set[str] = set()
            urls: list[str] = []
            for href in hrefs or []:
                match = JOB_INFO_PATTERN.search(href)
                if match:
                    job_id = match.group(1)
                    if job_id not in seen:
                        seen.add(job_id)
                        urls.append(urljoin(BASE_URL, match.group(0)))
            return urls

        self._newest_first(collect)
        urls = collect()
        if urls:
            return self._further_down(urls, collect, max_count)

        # Fallback: some layouts hide the feed behind a nav tab.
        for tab_name in ("Jobs", "Job Matches", "Recommended"):
            try:
                tab = page.get_by_role("link", name=tab_name).or_(
                    page.get_by_role("button", name=tab_name)
                ).first
                if tab.count() and tab.is_visible():
                    tab.click()
                    page.wait_for_timeout(2500)
                    urls = collect()
                    if urls:
                        return urls[:max_count]
            except PWError:
                continue

        self.session.dump_debug(page, "no-job-links")
        raise HumanNeeded(
            "unknown_page",
            "Could not find any job links (/jobs/info/...) on the Jobright "
            "home page. A debug dump was saved - the logged-in layout may "
            "have changed and needs a selector update.",
        )

    def _newest_first(self, collect) -> None:
        """Set the menu above the list ("Recommended") to "Most Recent" and wait for the
        new order. If that does not work, the list is used as it is."""
        page = self.page
        now = page.locator(".ant-select-selection-item", has_text=re.compile(r"^\s*(Recommended|Top Matched|Most Recent)\s*$"))
        menu = page.locator(".ant-select").filter(has=now).first
        try:
            menu.wait_for(timeout=8000)              # it appears a little after the list
            if "Most Recent" not in now.first.inner_text():
                before = last = collect()
                menu.click(timeout=5000)
                page.locator(".ant-select-item-option", has_text="Most Recent").first.click(timeout=5000)
                for _ in range(20):                  # up to 10 seconds
                    page.wait_for_timeout(500)
                    links = collect()
                    if links and links != before and links == last:
                        break
                    last = links
            log.info("Jobright's list is set to Most Recent.")
        except PWError as exc:
            log.warning("Could not set Jobright's list to Most Recent (%s); using the order it shows.", type(exc).__name__)

    def _further_down(self, urls: list[str], collect, max_count: int) -> list[str]:
        """The list shows a few jobs and adds more as it is scrolled. If that does not
        work, the jobs it shows are used."""
        page = self.page
        try:
            while len(urls) < max_count:
                page.locator('a[href*="/jobs/info/"]:visible').last.hover(timeout=3000)
                page.mouse.wheel(0, 5000)
                more: list[str] = []
                for _ in range(6):                   # up to 3 seconds
                    page.wait_for_timeout(500)
                    more = [url for url in collect() if url not in urls]
                    if more:
                        break
                if not more:
                    break
                urls = urls + more
        except PWError as exc:
            log.warning("Could not scroll Jobright's list (%s).", type(exc).__name__)
        return urls[:max_count]

    # --- job detail ---------------------------------------------------- #
    def scrape_job(self, job_url: str) -> Job:
        page = self.page
        self.goto(job_url)
        try:
            page.wait_for_selector("h1", timeout=15000)
        except PWTimeout:
            self.session.dump_debug(page, "job-no-h1")
            raise JobErrorPublic(f"Job page did not render a title: {job_url}")

        data = page.evaluate(
            """() => {
                const clean = s => (s || '').replace(/\\u00a0/g, ' ')
                                      .replace(/[ \\t]+/g, ' ');
                const text = el => clean(el && el.textContent ? el.textContent.trim() : '');
                const main = document.querySelector('main main') ||
                             document.querySelector('main') || document.body;
                const h1 = main.querySelector('h1');
                let company = '';
                for (const h of main.querySelectorAll('h1,h2,h3')) {
                    const t = text(h);
                    if (t.includes('·')) { company = t.split('·')[0].trim(); break; }
                }
                // Walk h2/h3/h4 sections; body = following siblings until the
                // next heading. textContent (not innerText) so collapsed
                // sections are still captured.
                const isHeading = n => n && /^H[1-4]$/.test(n.tagName);
                const sections = [];
                for (const h of main.querySelectorAll('h2,h3,h4')) {
                    const name = text(h);
                    if (!name) continue;
                    let body = '';
                    let node = h.nextElementSibling;
                    while (node && !isHeading(node)) {
                        body += ' ' + (node.textContent || '');
                        node = node.nextElementSibling;
                    }
                    sections.push([name, clean(body).trim()]);
                }
                // Intro sentence ("... is hiring a ..."): the smallest
                // matching block, so a page wrapper doesn't win.
                let intro = '';
                let introLen = Infinity;
                for (const el of main.querySelectorAll('p, div')) {
                    const t = clean(el.textContent || '');
                    if (/is hiring/i.test(t) && t.length < 800 && t.length < introLen) {
                        intro = t.trim();
                        introLen = t.length;
                    }
                }
                // Jobright's own label: "Internship", "Full-time", ...
                let type = '';
                try {
                    type = JSON.parse(document.getElementById('__NEXT_DATA__').textContent)
                        .props.pageProps.dataSource.jobResult.employmentType || '';
                } catch (e) {}
                return {
                    title: text(h1),
                    type,
                    company,
                    sections,
                    intro,
                    full: clean(main.innerText || ''),
                };
            }"""
        )

        title = (data.get("title") or "").strip()
        company = (data.get("company") or "").strip()
        if not title:
            self.session.dump_debug(page, "job-no-title")
            raise JobErrorPublic(f"Could not read job title on {job_url}")

        match = JOB_INFO_PATTERN.search(job_url)
        job_id = match.group(1) if match else job_url.rsplit("/", 1)[-1]

        full_text = (data.get("full") or "").replace("\u00a0", " ")
        description = self._build_description(data.get("intro") or "",
                                              data.get("sections") or [])
        meta = self._extract_meta(full_text, description)
        if data.get("type"):
            meta["type"] = str(data["type"])

        if len(description) < 150:
            self.session.dump_debug(page, "job-thin-description")
            log.warning("Description looked thin (%d chars) - check debug dump.",
                        len(description))

        log.info("Scraped job %s: '%s' @ '%s' (%d chars of description)",
                 job_id, title, company, len(description))
        return Job(
            job_id=job_id,
            url=job_url,
            title=title,
            company=company,
            description=description,
            meta=meta,
        )

    @staticmethod
    def _build_description(intro: str, sections: list) -> str:
        """Assemble the job description from the structural section walk.

        Sections appear in DOM order; company-research sections (Company,
        H1B Sponsorship, Funding, ...) mark the end of the job content.
        """
        stop = {"company", "h1b sponsorship", "funding", "leadership team",
                "recent news"}
        parts: list[str] = []
        if intro:
            parts.append(intro)
        for name, body in sections:
            if name.strip().lower() in stop:
                break
            if body:
                parts.append(f"## {name}\n{body}")
        return re.sub(r"\n{3,}", "\n\n", "\n\n".join(parts)).strip()

    @staticmethod
    def _extract_meta(full_text: str, description: str) -> dict[str, str]:
        meta: dict[str, str] = {}
        salary = re.search(r"\$[\d,.]+\s*[Kk]?/?(?:yr|year|hr|hour)?", full_text)
        if salary:
            meta["salary"] = salary.group(0).strip()
        location = re.search(
            r"\n([A-Z][A-Za-z .'-]+,\s*(?:[A-Z]{2}|[A-Z][a-z]+))\n", full_text
        )
        if location and location.group(1) not in description[:80]:
            meta.setdefault("location", location.group(1).strip())
        for keyword, label in (
            ("Full-time", "type"), ("Part-time", "type"),
            ("Contract", "type"), ("Internship", "type"),
            ("Remote", "work_mode"), ("Hybrid", "work_mode"),
            ("On-site", "work_mode"),
        ):
            if re.search(rf"\n{keyword}\n", full_text) or f" {keyword} " in full_text:
                meta[label] = keyword
                break
        return meta

    # --- apply link ---------------------------------------------------- #
    def resolve_apply_url(self, job_url: str) -> str:
        """Find the employer's page; if the app cannot, ask the person to."""
        try:
            return self._find_apply_url(job_url)
        except JobErrorPublic:
            if not (self.ask and interactive()):
                raise
        self.goto(job_url)
        before = set(self.session.context.pages)
        pause_until_user_done(
            "I could not open the employer's application page. In the browser window, "
            "press Jobright's Apply button until the employer's page is showing, then "
            "carry on here. (Carry on without doing it to skip this job.)")
        target = newest_page(self.session.context, before, None)
        url = target.url if target is not None else self.page.url
        close_new(self.session.context, before)
        if url.startswith("http") and "jobright.ai" not in url:
            log.info("Apply URL from the page you opened: %s", url)
            return url
        raise JobErrorPublic(f"Could not resolve an apply URL for {job_url}")

    def _find_apply_url(self, job_url: str) -> str:
        """Get the external application URL.

        1. Any external ATS link already present in the page.
        2. Click APPLY NOW and capture the popup/new tab it opens.
        3. Regex-scan the rendered HTML as a last resort.
        """
        page = self.page
        self.goto(job_url)
        page.wait_for_timeout(1500)

        data_link = page.evaluate(
            r"""() => {
                const node = document.getElementById('__NEXT_DATA__');
                if (!node) return '';
                const found = {};
                const walk = o => {
                    if (!o || typeof o !== 'object') return;
                    for (const [k, v] of Object.entries(o)) {
                        if (typeof v === 'string' && /^(apply_?(job_?)?(link|url)|original_?(job_?)?(post_?)?(link|url))$/i.test(k)
                            && /^https?:/.test(v) && !/jobright\.ai/.test(v)) found[k.toLowerCase()] ??= v;
                        else walk(v);
                    }
                };
                try {
                    const props = JSON.parse(node.textContent).props.pageProps;
                    walk(props.dataSource);
                    // Elsewhere only if the job itself had none, so that a
                    // "similar job" is never applied to by mistake.
                    if (!Object.keys(found).length && !props.dataSource) walk(props.jobDetail || props.job);
                } catch (e) {}
                const pick = re => Object.entries(found).find(([k]) => re.test(k));
                const hit = pick(/^apply/) || pick(/^original/);
                return hit ? hit[1] : '';
            }"""
        )
        if data_link:
            log.info("Apply URL found in the page data: %s", data_link)
            return data_link

        external = page.evaluate(
            """() => {
                for (const a of document.querySelectorAll('a[href]')) {
                    const href = a.href || '';
                    if (/original (job )?post/i.test(a.innerText || '') && /^https?:/.test(href)
                        && !/jobright\.ai/.test(href)) return href;
                    if (/greenhouse|lever\\.co|myworkday|ashbyhq|smartrecruiters|workable|jobvite|icims|taleo|breezy|recruitee|applytojob|bamboohr|paylocity|dayforce|eightfold|oraclecloud/i.test(href)) {
                        return href;
                    }
                }
                return '';
            }"""
        )
        if external:
            log.info("Apply URL found in page links: %s", external)
            return external

        apply_button = page.get_by_role(
            "button", name=re.compile("apply now", re.IGNORECASE)
        ).first
        if not apply_button.count():
            apply_button = page.locator('button[class*="applyButton"]').first
        if not apply_button.count():
            apply_button = ai_find(page, self.assistant, "apply to this job", FORBIDDEN)
        if apply_button is None or not apply_button.count():
            self.session.dump_debug(page, "no-apply-button")
            raise JobErrorPublic(f"No APPLY NOW button found on {job_url}")

        before = set(self.session.context.pages)
        dismiss_popups(page, self.assistant)
        try:
            apply_button.click()
        except PWError as exc:
            raise JobErrorPublic(f"Could not click APPLY NOW: {exc}")

        url = ""
        inspected = False
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            target = newest_page(self.session.context, before, None)
            if target is not None:
                url = target.url
            elif not page.url.startswith((BASE_URL, "about:")):
                url = page.url                      # it navigated in the same tab
            if url and ("jobright.ai" not in url or
                        any(p in url.lower() for p in ("signin", "signup", "sign-up", "login"))):
                break
            page.wait_for_timeout(1000)
            if not url:
                self._follow_apply_modal(page)
                if not inspected and time.monotonic() > deadline - 30:
                    inspected = True
                    other = ai_find(page, self.assistant,
                                    "continue to the employer's application site", FORBIDDEN)
                    if other is not None:
                        try:
                            other.click(timeout=3000)
                        except PWError:
                            pass
        close_new(self.session.context, before)
        if url:
            if any(p in url.lower() for p in ("signin", "signup", "sign-up", "login")) \
                    and "jobright.ai" in url:
                raise HumanNeeded("login_wall", f"Apply clicked but landed on {url}")
            if "jobright.ai" not in url:
                log.info("Apply URL from the new page: %s", url)
                return url

        page.goto(job_url, wait_until="domcontentloaded")
        html = page.content()
        ats_matches = ATS_URL_PATTERN.findall(html)
        if ats_matches:
            log.info("Apply URL found by HTML scan.")
            return ats_matches[0]
        self.session.dump_debug(page, "no-apply-url")
        raise JobErrorPublic(f"Could not resolve an apply URL for {job_url}")

    def _follow_apply_modal(self, page: Page) -> None:
        """APPLY NOW sometimes shows a box first ("apply without customizing")."""
        try:
            choice = page.locator('[role="dialog"], .ant-modal-wrap').get_by_role(
                "button", name=re.compile(
                    r"apply (now|without|on|directly)|continue to|employer|company (site|website)",
                    re.IGNORECASE)).first
            if choice.count() and choice.is_visible():
                choice.click(timeout=3000)
                return
        except PWError:
            return
        dismiss_popups(page, self.assistant, rounds=1)

    # --- Jobright's own resume tool ------------------------------------ #
    def try_resume_tool(self, job_url: str, out_dir: Path) -> Path | None:
        """Try Jobright's 'Optimize my Resume' tool. Returns the path to a
        downloaded tailored PDF, or None when the tool is not workable
        (then the caller falls back to the LLM)."""
        page = self.page
        page.goto(job_url, wait_until="domcontentloaded")
        button = page.get_by_role(
            "button", name=re.compile("optimize my resume", re.IGNORECASE)
        ).first
        if not button.count():
            button = page.locator('button[class*="resume-match"]').first
        if not button.count():
            log.info("Jobright resume tool: button not found -> LLM fallback.")
            return None
        try:
            button.click()
        except PWError as exc:
            log.info("Jobright resume tool: click failed (%s) -> LLM fallback.", exc)
            return None

        page.wait_for_timeout(4000)

        # The tool may open in the same page, a drawer, or a new tab.
        candidate_pages: list[Page] = [page] + [
            p for p in self.session.context.pages if p is not page
        ]
        for candidate in candidate_pages:
            if candidate.is_closed():
                continue
            body_text = ""
            try:
                body_text = (candidate.inner_text("body") or "").lower()
            except PWError:
                continue
            if any(word in body_text for word in ("upload your resume", "upload a resume", "add your resume")):
                log.info("Jobright resume tool wants a manual upload -> LLM fallback.")
                return None
            for selector in (
                'button:has-text("Download")',
                'a:has-text("Download")',
                "a[download]",
                'button:has-text("Export")',
                'button:has-text("Download PDF")',
            ):
                try:
                    target = candidate.locator(selector).first
                    if target.count() and target.is_visible():
                        with candidate.expect_download(timeout=30000) as download_info:
                            target.click()
                        download = download_info.value
                        out_dir.mkdir(parents=True, exist_ok=True)
                        out_path = (out_dir / f"jobright-resume-{download.suggested_filename}").resolve()
                        download.save_as(str(out_path))
                        log.info("Jobright resume tool produced: %s", out_path)
                        return out_path
                except PWError:
                    continue
        log.info("Jobright resume tool: no downloadable tailored resume -> LLM fallback.")
        try:
            page.keyboard.press("Escape")
        except PWError:
            pass
        return None


class JobErrorPublic(Exception):
    """Raised for scraping problems on the Jobright site itself."""


# Keep a single importable alias so callers can catch both.
JobScrapeError = JobErrorPublic
