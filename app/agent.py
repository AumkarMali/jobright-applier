"""JobAgent: the orchestration loop.

Browser code stays in app/web/*; this module only coordinates, so the same
loop can later be driven by a scheduler for 24/7 operation on a VM.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import traceback
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import Error as PWError

from app import VERSION, watch
from app.answers import FILE_NAME as ANSWERS_FILE, AnswerBook
from app.applied import applied_before, url_key
from app.assist import Assistant
from app.config import Settings
from app.db import JobStore
from app.exclude import is_internship, on_dice, on_tiktok, past_employer_of, phd_only, skips
from app.facts import sensitive
from app.sources import find_posting
from app.human import HumanNeeded, confirm
from app.llm import LLMClient, LLMError, tailor_resume
from app import own_resume
from app.paths import app_home
from app.profile import ProfileData
from app.resume import render_resume_pdf
from app.web.ats import apply_to_job
from app.web.browser import BrowserSession, save_screenshot
from app.web.jobright import JOB_INFO_PATTERN, JobrightDriver, JobErrorPublic
from app.web.tabs import close_new, is_real

log = logging.getLogger(__name__)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40] or "job"


# Problems that would hit every following job too.
STOPS_THE_RUN = {"llm_unavailable", "interactive_input"}
MAX_BLOCKED_IN_A_ROW = 3


@dataclass
class Prepared:
    job_id: str
    url: str
    job: object
    apply_url: str
    out_pdf: Path
    resume_pdf: Path | None = None      # already on disk
    tailoring: Future | None = None     # the AI still writing


def _background(fn) -> Future:
    """Run fn in a thread that never keeps the app open after you quit."""
    future: Future = Future()

    def work() -> None:
        try:
            future.set_result(fn())
        except BaseException as exc:  # noqa: BLE001 - handed to the caller
            future.set_exception(exc)

    threading.Thread(target=work, daemon=True).start()
    return future


class JobAgent:
    def __init__(
        self,
        settings: Settings,
        profile: ProfileData,
        base_resume_md: str,
        store: JobStore,
        auto: bool = False,
        limit: int = 1,
        try_jobright_resume_tool: bool = True,
    ) -> None:
        self.settings = settings
        self.profile = profile
        self.base_resume_md = base_resume_md
        self.store = store
        self.auto = auto
        self.limit = limit
        self.try_jobright_resume_tool = try_jobright_resume_tool
        self.own_resume: Path | None = None      # set when you chose to send your own file
        self.skips: set[str] = set()             # kinds you ticked under "Jobs to skip"

    # ------------------------------------------------------------------ #
    def run(self) -> dict:
        processed = 0
        skipped = 0
        self.tried = 0                      # sent or not: a failed job is not replaced by another
        self.blocked_in_a_row = 0
        self.stopped = False
        self.needs_you: list[str] = []
        print(f"Job Applier {VERSION}")
        self.skips = skips()
        self.own_resume = own_resume.file() if own_resume.mode() == "own" else None
        if own_resume.mode() == "own" and self.own_resume is None:
            raise RuntimeError("You chose to send your own resume, but no file is saved. Choose one on the My info tab.")
        with BrowserSession(self.settings) as session:
            driver = JobrightDriver(session, self.settings)
            self.assistant = self._make_assistant()
            driver.assistant = self.assistant
            driver.ask = not self.auto
            driver.ensure_logged_in()

            links = driver.list_job_links()
            log.info("Found %d candidate job links on the feed.", len(links))
            already = self.store.processed_ids()
            unwanted = {f"skipped_{kind}" for kind in self.skips} | ({"blocked_login-wall"} if "account" in self.skips else set())
            queue = []
            for url in links:
                job_id = self._job_id(url)
                if job_id in already or (self.store.get(job_id) or {}).get("status") in unwanted:
                    log.info("Skipping %s - already processed.", job_id)
                    skipped += 1
                else:
                    queue.append(url)
            # New jobs, and those that only waited for your answers, before ones that failed.
            queue.sort(key=lambda url: (self.store.get(self._job_id(url)) or {}).get("status", "").startswith(
                ("failed", "blocked_")) and "required-field" not in self.store.get(self._job_id(url))["status"])

            def take(held: int = 0) -> Prepared | None:
                nonlocal skipped
                while queue and not self.stopped and self.tried + held < self.limit:
                    url = queue.pop(0)
                    ok, item = self._guarded(
                        session, url, lambda: self._prepare(session, driver, url))
                    if item is not None:
                        return item
                    if ok:
                        skipped += 1
                    else:
                        self.tried += 1
                return None

            ahead: Prepared | None = None
            while self.tried < self.limit and not self.stopped:
                current, ahead = ahead or take(), None
                if current is None:
                    break
                # Get the next job ready while the AI writes this resume and
                # while you look over this application.
                ahead = take(held=1)
                ok, _ = self._guarded(
                    session, current.url, lambda: self._apply(session, current))
                if (self.store.get(current.job_id) or {}).get("status") == "skipped_account":
                    skipped += 1                     # not a try: on to the next job
                    continue
                self.tried += 1
                if ok:
                    processed += 1
                    self.blocked_in_a_row = 0

        if self.needs_you:
            print("\nThese need you (they are retried next run):")
            for line in self.needs_you:
                print(f"   - {line}")
        return {"processed": processed, "skipped_known": skipped}

    def _guarded(self, session: BrowserSession, url: str, step):
        """Run one step of one job. A problem is recorded and the run goes on."""
        job_id = self._job_id(url)
        try:
            return True, step()
        except HumanNeeded as exc:
            if exc.reason == "already_applied":
                self._mark(job_id, url, "skipped_already_applied", error=exc.detail)
                print(f"   Skipping: {exc.detail}")
                return True, None
            # Once send was pressed, only a visible rejection allows another try.
            row = self.store.get(job_id) or {}
            if row.get("status") == "sending" and exc.reason != "not_sent":
                self._mark(job_id, url, "submitted_unconfirmed", error=str(exc))
                self.needs_you.append(f"check whether it arrived: {url}")
                return False, None
            if exc.reason == "login_wall" and "account" in self.skips:
                self._mark(job_id, url, "skipped_account", error=f"You chose to skip these: the site wants an account. {exc.detail}")
                print(f"   Skipping {row.get('company') or 'this job'}: the site wants an account.")
                return True, None
            self._mark(job_id, url, "blocked_" + exc.reason.replace("_", "-"), error=str(exc))
            save_screenshot_safe(session, self.settings, f"blocked-{job_id}")
            log.error("Blocked (%s): %s", exc.reason, exc.detail)
            self.needs_you.append(f"{exc.reason.replace('_', ' ')}: {url}")
            if exc.reason != "unknown_required_field":   # questions for you, not a fault
                self.blocked_in_a_row += 1
            if exc.reason in STOPS_THE_RUN or self.blocked_in_a_row >= MAX_BLOCKED_IN_A_ROW:
                self.stopped = True
                print(f"\n!! Stopped: {exc.reason}\n   {exc.detail}\n"
                      "   Fix the issue, then run again.\n")
            else:
                print(f"!! Could not finish this one ({exc.reason}): {exc.detail}\n"
                      + ("   Moving on to the next job." if self.tried + 1 < self.limit else
                         "   That was the number of jobs you asked for, so the run ends here."))
        except Exception as exc:  # noqa: BLE001 - one bad job must not kill the run
            log.error("Job %s failed: %s\n%s", job_id, exc, traceback.format_exc(limit=4))
            sent = (self.store.get(job_id) or {}).get("status") == "sending"
            self._mark(job_id, url, "submitted_unconfirmed" if sent else "failed",
                       error=str(exc)[:500])
            save_screenshot_safe(session, self.settings, f"failed-{job_id}")
            self.needs_you.append(f"failed ({exc.__class__.__name__}): {url}")
            print(f"!! Job failed ({exc.__class__.__name__}: {exc}).")
        finally:
            row = self.store.get(job_id) or {}
            watch.end(status=row.get("status"), error=row.get("error"))
        return False, None

    # ------------------------------------------------------------------ #
    @staticmethod
    def _job_id(url: str) -> str:
        match = JOB_INFO_PATTERN.search(url)
        return match.group(1) if match else url

    def _make_assistant(self) -> Assistant:
        # Free AI queues can take minutes, so give it the full AI timeout.
        # What you answered before helps with the next wording. Personal and legal answers
        # (gender, visa, ...) are only reused word for word and never sent to the AI.
        told = "\n".join(f"{' '.join(q['question'].split())}: {', '.join([q['answer']] if isinstance(q['answer'], str) else q['answer'])}"
                         for q in AnswerBook(self.settings.data_dir / ANSWERS_FILE).answered()
                         if q.get("question") and not q["key"].startswith("file:") and not sensitive(q["question"]))
        return Assistant(self._client(retries=1), "\n\n".join(
            filter(None, [self.profile.raw_md, told and "## Questions answered before\n" + told, self.base_resume_md])))

    def process_job(self, session: BrowserSession, driver: JobrightDriver,
                    job_url: str) -> bool | None:
        item = self._prepare(session, driver, job_url)
        if item is None:
            return False
        self._apply(session, item)
        return None

    def _prepare(self, session: BrowserSession, driver: JobrightDriver,
                 job_url: str) -> Prepared | None:
        """Read the job, find the employer's page and start on the resume.
        None means the job is skipped on purpose."""
        job_id = self._job_id(job_url)
        self.store.upsert(job_id, job_url, status="new")

        job = driver.scrape_job(job_url)
        self.store.upsert(job_id, job_url, company=job.company, title=job.title,
                          status="scraped")

        def worked_here(apply_url: str = "") -> bool:
            if not past_employer_of(job.company, apply_url,
                                    self.profile.raw_md, self.base_resume_md):
                return False
            self.store.upsert(job_id, job_url, company=job.company, title=job.title,
                              status="skipped_worked_there",
                              error="You already worked here (it is in your resume).")
            print(f"   Skipping {job.company}: it is already in your work history.")
            return True

        def unwanted(apply_url: str = "") -> bool:
            """One of the kinds you ticked under "Jobs to skip"."""
            if "not_intern" in self.skips and not is_internship(job.title, job.meta.get("type", "")):
                kind, why = "not_intern", "it is not an internship"
            elif "dice" in self.skips and on_dice(job.company, apply_url):
                kind, why = "dice", "it is a Dice job"
            elif "tiktok" in self.skips and on_tiktok(job.company, apply_url):
                kind, why = "tiktok", "it is a TikTok job"
            elif "phd" in self.skips and not apply_url and phd_only(job.title, job.description, self.assistant):
                kind, why = "phd", "it is a PhD job"
            else:
                return False
            self.store.upsert(job_id, job_url, company=job.company, title=job.title, status=f"skipped_{kind}",
                              error=f"You chose to skip these: {why}.")
            print(f"   Skipping '{job.title}' at {job.company}: {why}.")
            return True

        if worked_here() or self._applied_already(job_id, job_url, job) or unwanted():
            return None

        # Find the employer's page first, so no minutes are spent on a resume
        # for a job that cannot be opened.
        try:
            apply_url = driver.resolve_apply_url(job_url)
        except JobErrorPublic:
            apply_url = find_posting(job.company, job.title)
            if not apply_url:
                raise
            print(f"   Found it on {job.company}'s own job board instead.")
        log.info("Apply URL: %s", apply_url)
        if worked_here(apply_url) or self._applied_already(job_id, job_url, job, apply_url) or unwanted(apply_url):
            return None
        self.store.set_apply_url(job_id, apply_url)

        if self.own_resume is not None:
            print(f"   Resume: sending your own file, {self.own_resume.name}.")
            return Prepared(job_id, job_url, job, apply_url, self.own_resume, self.own_resume)

        # Same resume + same job = same file, so a retry does not wait again.
        digest = hashlib.sha1(
            f"{self.base_resume_md}\0{job.description}".encode()).hexdigest()[:8]
        out_pdf = (self.settings.resume_dir /
                   f"{job.job_id}-{_slug(job.company or job.title)}-{digest}.pdf").resolve()
        item = Prepared(job_id, job_url, job, apply_url, out_pdf)

        if out_pdf.exists() and out_pdf.stat().st_size > 500:
            print(f"   Resume: reusing the one already made for {job.company}.")
            item.resume_pdf = out_pdf
            return item

        if self.try_jobright_resume_tool:
            try:
                item.resume_pdf = driver.try_resume_tool(job.url, self.settings.resume_dir)
            except Exception as exc:  # noqa: BLE001
                log.warning("Jobright resume tool attempt failed: %s", exc)
            if item.resume_pdf is not None:
                print(f"   Resume: tailored by Jobright's own tool -> {item.resume_pdf}")
                return item
            self.try_jobright_resume_tool = False      # do not try again this run
            print("   Resume: Jobright tool not workable -> LLM fallback.")

        print(f"   Resume: {self.settings.model} is tailoring one for {job.company} ...")
        client = self._client()
        item.tailoring = _background(lambda: tailor_resume(
            client, self.base_resume_md, job.title, job.company, job.description))
        return item

    def _fill_and_send(self, session: BrowserSession, item: Prepared,
                       resume_pdf: Path, apply_url: str):
        job, job_id, job_url = item.job, item.job_id, item.url
        before = set(session.context.pages)
        page = session.new_page()
        self.assistant.job = f"{job.title} at {job.company}\nFound on Jobright, an online job board.\n{job.description}"
        try:
            page.goto(apply_url, wait_until="domcontentloaded")
            try:                                   # go as soon as the form is up
                page.wait_for_load_state("networkidle", timeout=4000)
            except PWError:
                pass
            return apply_to_job(
                page=page,
                profile=self.profile,
                resume_pdf=str(resume_pdf),
                auto=self.auto,
                confirm_submit=self._confirm_submit,
                assistant=self.assistant,
                book=AnswerBook(self.settings.data_dir / ANSWERS_FILE),
                company=job.company,
                transcript=app_home() / "transcript.pdf",
                skip_account="account" in self.skips,
                before_send=lambda: self.store.upsert(
                    job_id, job_url, status="sending", resume_path=str(resume_pdf),
                    error="send was pressed - check for a confirmation email"),
            )
        finally:
            save_screenshot_safe(session, self.settings, f"apply-{job_id}")
            close_new(session.context, before)

    def _applied_already(self, job_id: str, job_url: str, job, apply_url: str = "") -> bool:
        why = applied_before(self.store, self.settings.data_dir / "applied",
                             job.company, apply_url)
        if not why:
            return False
        self.store.upsert(job_id, job_url, company=job.company, title=job.title,
                          status="skipped_duplicate", error=why)
        print(f"   Skipping: {why}.")
        return True

    def _finish_resume(self, item: Prepared) -> Path:
        if item.resume_pdf is not None:
            return item.resume_pdf
        try:
            tailored_md = item.tailoring.result()
        except LLMError as exc:
            raise HumanNeeded(
                "llm_unavailable",
                f"Resume tailoring failed: {exc}. Check the AI key, model "
                "and connectivity (Home page > Your AI > Test it), then re-run.",
            )
        item.out_pdf.parent.mkdir(parents=True, exist_ok=True)
        item.out_pdf.with_suffix(".md").write_text(tailored_md, encoding="utf-8")
        pdf_path = render_resume_pdf(tailored_md, item.out_pdf)
        print(f"   Resume: LLM-tailored PDF -> {pdf_path}")
        return pdf_path

    def _apply(self, session: BrowserSession, item: Prepared) -> None:
        job, job_id, job_url = item.job, item.job_id, item.url
        # Checked again: the job before this one may have been the same company.
        if self._applied_already(job_id, job_url, job, item.apply_url):
            return
        watch.start(self.settings.data_dir / "watch", job.company or job.title, job=job.title, url=item.apply_url, auto=self.auto)
        resume_pdf = self._finish_resume(item)
        watch.note("resume", file=resume_pdf.name)
        self.store.upsert(job_id, job_url, company=job.company, title=job.title,
                          status="resume_ready", resume_path=str(resume_pdf))

        try:
            result = self._fill_and_send(session, item, resume_pdf, item.apply_url)
        except HumanNeeded as exc:
            # No form there? Try the employer's own job board, but never after
            # send was pressed.
            sent = (self.store.get(job_id) or {}).get("status") == "sending"
            other = "" if sent or exc.reason != "unknown_page" else \
                find_posting(job.company, job.title)
            if not other or url_key(other) == url_key(item.apply_url):
                raise
            print(f"   That link had no form; trying {job.company}'s own job board.")
            self.store.set_apply_url(job_id, other)
            result = self._fill_and_send(session, item, resume_pdf, other)

        if result.submitted:
            # Covers both --auto and review mode (where the user confirmed).
            status = "submitted"
        elif result.declined:
            status = "dry_run_declined"
        else:
            status = "submitted_unconfirmed"
        self.store.upsert(
            job_id, job_url, company=job.company, title=job.title,
            status=status, error="; ".join(result.notes)[:500],
            resume_path=str(resume_pdf),
        )
        print(f"\n== Done: '{job.title}' @ {job.company} -> status: {status}")
        if result.confirmation:
            print(f"   Confirmation: {result.confirmation}")

    # ------------------------------------------------------------------ #
    def _client(self, timeout=None, retries=None) -> LLMClient:
        return LLMClient(
            base_url=self.settings.llm_base_url,
            api_key=self.settings.llm_api_key,
            model=self.settings.model,
            timeout=timeout or self.settings.llm_timeout,
            max_retries=self.settings.llm_max_retries if retries is None else retries,
            backoff_base=self.settings.llm_backoff_base,
            reasoning_effort=self.settings.reasoning_effort,
        )

    # ------------------------------------------------------------------ #
    def _confirm_submit(self, prompt: str) -> bool:
        if self.auto:
            return True
        return confirm(prompt + " Type 'y' to submit, 'n' to skip this job.")

    def _mark(self, job_id: str, url: str, status: str, error: str = "") -> None:
        try:
            existing = self.store.get(job_id)
            self.store.upsert(
                job_id, url,
                company=(existing or {}).get("company", ""),
                title=(existing or {}).get("title", ""),
                status=status, error=error[:500],
                resume_path=(existing or {}).get("resume_path", ""),
            )
        except Exception:  # noqa: BLE001
            log.warning("Could not record status for %s", job_id)


def save_screenshot_safe(session: BrowserSession, settings: Settings,
                         name: str) -> None:
    # Newest real tab first; the leftover blank tab is never the interesting one.
    for page in reversed(list(session.context.pages)):
        if is_real(page):
            path = save_screenshot(page, settings.screenshot_dir, name)
            if str(path):
                return
