#!/usr/bin/env python3
"""Cross-platform smoke test (also run by CI on ubuntu/windows/macos).

Touches NO real websites: it only imports modules, loads config, parses the
markdown templates, exercises SQLite, the retrying LLM client against a
localhost stub, the markdown->PDF pipeline, and the ATS autofill engine on a
local file:// fixture page.

Run:  python tests/smoke_test.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, fn) -> None:
    try:
        fn()
        PASSED.append(name)
        print(f"  PASS  {name}")
    except Exception as exc:  # noqa: BLE001
        FAILED.append((name, str(exc)))
        print(f"  FAIL  {name}: {exc}")


def make_stub_llm_server(fail_times: int) -> tuple[HTTPServer, str]:
    """Local stub that returns 429 `fail_times` times, then a chat completion."""
    calls = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            calls["n"] += 1
            if calls["n"] <= fail_times:
                self.send_response(429)
                self.end_headers()
                return
            body = json.dumps({
                "choices": [{"message": {"content": "# Stub Resume\n\nWorks."}}],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:  # silence
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}/v1"


# --------------------------------------------------------------------- #
def test_imports() -> None:
    import main  # noqa: F401
    from app import agent, config, db, llm, logsetup, profile, resume  # noqa: F401
    from app.web import ats, browser, jobright  # noqa: F401


def make_settings(tmp: Path):
    import os

    os.environ["DATA_DIR"] = str(tmp / "data")
    os.environ["NVIDIA_API_KEY"] = "stub-key"
    os.environ["LLM_BACKOFF_BASE"] = "0.05"
    for var in ("HEADLESS", "MODEL", "LLM_BASE_URL"):
        os.environ.pop(var, None)
    from app.config import Settings

    settings = Settings.load()
    settings.ensure_dirs()
    return settings


def test_config_and_dirs() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="jr-smoke-"))
    settings = make_settings(tmp)
    assert settings.data_dir.exists(), settings.data_dir
    assert settings.db_file.parent == settings.data_dir
    assert settings.headless is False, "HEADLESS must default to false"
    assert settings.model == "z-ai/glm-5.3-flash"
    globals()["_SMOKE_TMP"] = tmp


def test_profile_parsing() -> None:
    from app.profile import parse_profile

    md = (
        "# Profile\n## Contact\nName: Test User\nEmail: t@e.st\n"
        "## Work Authorization\nRequires sponsorship: No\n"
        "## Standard Q&A\nYears of experience: 7\n"
        "## Work History\n### Corp - Dev (2020 - Now)\n- did things\n"
    )
    p = parse_profile(md)
    assert p.get_value("email") == "t@e.st"
    assert p.get_value("full_name") == "Test User"
    assert p.get_value("sponsorship") == "No"
    assert p.get_value("years_experience") == "7"
    assert "did things" in p.work_history_md


def test_sqlite_store() -> None:
    tmp = Path(globals()["_SMOKE_TMP"])
    from app.db import JobStore

    store = JobStore(tmp / "data" / "test.sqlite3")
    store.upsert("abc123", "https://example/jobs/info/abc123",
                 company="Acme", title="Dev", status="new")
    assert store.get("abc123")["company"] == "Acme"
    store.set_status("abc123", "dry_run_filled")
    assert "abc123" in store.processed_ids()
    store.upsert("abc123", "https://example/jobs/info/abc123",
                 company="Acme", title="Dev", status="new")
    store.set_status("abc123", "failed")
    assert "abc123" not in store.processed_ids(), "failed jobs must be retryable"
    store.close()


def test_llm_retry_backoff() -> None:
    from app.llm import LLMClient

    server, url = make_stub_llm_server(fail_times=2)
    try:
        client = LLMClient(url, "stub", "stub-model",
                           max_retries=4, backoff_base=0.05, timeout=10)
        text = client.chat("sys", "user")
        assert text.startswith("# Stub Resume")
    finally:
        server.shutdown()


def make_picky_llm_server() -> tuple[HTTPServer, str, dict]:
    """Stub that behaves like a strict reasoning model: it rejects
    reasoning_effort, max_tokens, a non-default temperature and the system role."""
    seen: dict = {"calls": 0, "last": None, "auth": None}

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int, obj: dict) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            seen["calls"] += 1
            seen["auth"] = self.headers.get("Authorization")
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(n))
            seen["last"] = req
            if self.headers.get("Authorization") != "Bearer good-key":
                return self._reply(401, {"error": {"message": "Incorrect API key"}})
            if "reasoning_effort" in req:
                return self._reply(400, {"error": {"message":
                    "Unrecognized request argument supplied: reasoning_effort"}})
            if "max_tokens" in req:
                return self._reply(400, {"error": {"message":
                    "Unsupported parameter: 'max_tokens' is not supported with this "
                    "model. Use 'max_completion_tokens' instead."}})
            if "temperature" in req:
                return self._reply(400, {"error": {"message":
                    "Unsupported value: 'temperature' does not support 0.2 with this model."}})
            if any(m["role"] == "system" for m in req["messages"]):
                return self._reply(400, {"error": {"message":
                    "Unsupported value: 'messages[0].role' does not support 'system' with this model."}})
            self._reply(200, {"choices": [{"message": {"content": "ok-from-picky"}}]})

        def log_message(self, *args) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/v1", seen


def test_llm_any_provider_adapts() -> None:
    from app.llm import LLMClient, LLMError

    server, url, seen = make_picky_llm_server()
    try:
        # Forced reasoning_effort + strict model: client must adapt by itself.
        client = LLMClient(url, "good-key", "any-model", max_retries=0,
                           timeout=10, reasoning_effort="low")
        assert client.chat("sys", "user") == "ok-from-picky"
        assert seen["calls"] <= 5, seen["calls"]
        assert "reasoning_effort" not in seen["last"] and "max_tokens" not in seen["last"]
        assert seen["last"]["max_completion_tokens"] == 4096
        # Second call starts already adapted (one request, no 400s).
        before = seen["calls"]
        client.chat("sys", "user")
        assert seen["calls"] == before + 1
        # Automatic mode must not send reasoning_effort to a non-NVIDIA host.
        auto = LLMClient(url, "good-key", "m", max_retries=0, timeout=10)
        auto._token_param = "max_completion_tokens"
        auto._omit.add("temperature"); auto._merge_system = True
        auto.chat("s", "u")
        assert "reasoning_effort" not in seen["last"]
        # Wrong key gives a friendly error that names the key, not a traceback.
        bad = LLMClient(url, "wrong", "m", max_retries=0, timeout=10)
        try:
            bad.chat("s", "u")
            raise AssertionError("expected LLMError")
        except LLMError as exc:
            assert "API key" in str(exc) and "401" in str(exc), str(exc)
    finally:
        server.shutdown()
    # Key rules: required for remote services, optional for local ones (Ollama).
    try:
        LLMClient("https://api.example.com/v1", "", "m")
        raise AssertionError("remote service without key must fail")
    except LLMError:
        pass
    LLMClient("http://localhost:11434/v1", "", "llama3.1")


def test_llm_key_env_names() -> None:
    import os

    from app.config import Settings

    saved = {k: os.environ.get(k) for k in ("LLM_API_KEY", "NVIDIA_API_KEY", "REASONING_EFFORT")}
    try:
        os.environ.pop("LLM_API_KEY", None); os.environ.pop("REASONING_EFFORT", None)
        os.environ["NVIDIA_API_KEY"] = "legacy"
        assert Settings.load().llm_api_key == "legacy"
        assert Settings.load().reasoning_effort is None
        os.environ["LLM_API_KEY"] = "new"
        assert Settings.load().llm_api_key == "new"
        os.environ["LLM_API_KEY"] = ""  # explicit empty (e.g. Ollama) wins
        assert Settings.load().llm_api_key == ""
        os.environ["REASONING_EFFORT"] = ""
        assert Settings.load().reasoning_effort == ""
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_markdown_to_html() -> None:
    from app.resume import markdown_to_html

    html = markdown_to_html(
        "# Jane Doe\n\n**Bold** and *ital* and [x](https://e.co)\n"
        "## Experience\n- one\n- two\n"
    )
    assert "<h1>Jane Doe</h1>" in html
    assert "<strong>Bold</strong>" in html
    assert "<em>ital</em>" in html
    assert "<li>one</li>" in html
    assert "<h2>Experience</h2>" in html
    escaped = markdown_to_html("<script>alert(1)</script>")
    assert "<script>" not in escaped and "&lt;script&gt;" in escaped


def test_pdf_generation() -> None:
    tmp = Path(globals()["_SMOKE_TMP"])
    from app.resume import render_resume_pdf

    out = tmp / "sample-resume.pdf"
    md = ("# Smoke Test User\n\nCity | email@example.com | 555-0100\n\n"
          "## Summary\n\n- Cross-platform Playwright smoke test resume\n"
          "## Experience\n\n### Engineer - Example Corp (2020 - Present)\n\n"
          "- Built a PDF pipeline rendered with Chromium page.pdf()\n")
    path = render_resume_pdf(md, out)
    data = path.read_bytes()
    assert path.exists() and len(data) > 1000, "PDF too small"
    assert data[:5] == b"%PDF-", "not a PDF file"


def test_pdf_while_browser_session_open() -> None:
    """Regression: the real run renders the PDF while the applier's own Playwright
    session is open (this used to fail with 'Sync API inside the asyncio loop')."""
    tmp = Path(globals()["_SMOKE_TMP"])
    from playwright.sync_api import sync_playwright
    from app.resume import render_resume_pdf

    md = ("# Concurrent User\n\nCity | a@example.com\n\n## Experience\n\n"
          "### Engineer - Example Corp (2020 - Present)\n\n- Did a thing with real results\n" * 3)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            browser.new_page().set_content("<p>session is open</p>")
            path = render_resume_pdf(md, tmp / "while-open.pdf")
        finally:
            browser.close()
    assert path.read_bytes()[:5] == b"%PDF-"


def test_new_tab_popups_and_ai_answers() -> None:
    """Landing page with a cookie banner -> Apply opens a tab that starts blank ->
    form with a modal, an invisible reCAPTCHA and a question the profile lacks."""
    tmp = Path(globals()["_SMOKE_TMP"])
    from playwright.sync_api import sync_playwright
    from app.profile import parse_profile
    from app.web.ats import apply_to_job

    form = """<html><body>
      <div role="dialog" id="promo">Get job alerts!<button onclick="this.parentNode.remove()">No thanks</button></div>
      <iframe src="about:blank?recaptcha&size=invisible" style="width:256px;height:60px"></iframe>
      <script>/* recaptcha sitekey */</script>
      <form onsubmit="document.body.innerHTML='Thank you for applying';return false">
      <label for="n">Full name</label><input id="n" required>
      <label for="e">Email</label><input id="e" type="email" required>
      <label for="q">Favourite programming language</label><input id="q" required>
      <div class="x-go" role="button" onclick="this.closest('form').requestSubmit()">Fire away</div></form></body></html>"""
    (tmp / "form.html").write_text(form, encoding="utf-8")
    (tmp / "landing.html").write_text("""<html><body>
      <div role="dialog" id="c">We use cookies <button onclick="this.parentNode.remove()">Reject all</button></div>
      <button onclick="const w=window.open('');setTimeout(()=>w.location='form.html',1500)">Apply</button>
      </body></html>""", encoding="utf-8")

    class Fake:
        def choose_button(self, text, buttons):
            return None

        def answer(self, questions):
            assert questions[0]["question"] == "Favourite programming language", questions
            return {q["id"]: "Python" for q in questions}

        def choose_element(self, goal, url, elements):
            return next((i for i, e in enumerate(elements) if "x-go" in e), None)

    profile = parse_profile("# Profile\n\n## Contact\nName: Test Person\nEmail: t@example.com\n")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_context().new_page()
            page.goto((tmp / "landing.html").as_uri())
            result = apply_to_job(page, profile, str(tmp / "none.pdf"), auto=True,
                                  confirm_submit=lambda _: True, assistant=Fake())
        finally:
            browser.close()
    assert result.submitted, (result.filled, result.notes)
    assert any("Python [AI" in line for line in result.filled), result.filled


def test_autopilot_cannot_send() -> None:
    """The AI takes over a stuck page: it may move on and type, never send."""
    import re

    from playwright.sync_api import sync_playwright

    from app.web.autopilot import take_over
    from app.web.ats import ApplyResult

    posts: list[str] = []
    html = b"""<form id=f action=/send method=post><label>Nickname <input name=n></label>
      <button>Submit application</button></form>
      <div role=button tabindex=0 onclick="fetch('/send',{method:'POST'})">All good, go</div>
      <div role=button tabindex=0 onclick="document.title='moved'">Next</div>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html)

        def do_POST(self):  # noqa: N802
            posts.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    class Model:
        def chat(self, system, user, temperature=0.0, image=None):
            def ref(name):
                return re.search(name + r'"[^\n]*?\[ref=(\w+)\]', user).group(1)
            return json.dumps({"status": "ready", "actions": [
                {"do": "fill", "ref": ref("Nickname"), "value": "JT"},
                {"do": "click", "ref": ref("Submit application")},
                {"do": "click", "ref": ref("All good, go")},
                {"do": "click", "ref": ref("Next")}]})

    class Helper:
        client = Model()
        candidate = "Jane Test"

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        result = ApplyResult()
        take_over(page, Helper(), "unused.pdf", result)
        page.wait_for_timeout(500)
        assert page.locator("input").input_value() == "JT"
        assert page.title() == "moved", "Next was not clicked"
        assert not posts, f"something was sent: {posts}"
        browser.close()
    server.shutdown()


def test_run_keeps_going_and_prepares_ahead() -> None:
    """A blocked job counts as one of the jobs you asked for; the next resume starts early."""
    from types import SimpleNamespace

    import app.agent as agent_mod
    from app.human import HumanNeeded

    events: list[str] = []

    class Session:
        context = SimpleNamespace(pages=[])

        def __init__(self, settings):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class Driver:
        def __init__(self, *args):
            pass

        def ensure_logged_in(self):
            pass

        def list_job_links(self):
            return [f"https://jobright.ai/jobs/info/{c * 24}" for c in "abc"]

    class Agent(agent_mod.JobAgent):
        def _make_assistant(self):
            return None

        def _prepare(self, session, driver, url):
            events.append("prepare " + self._job_id(url)[0])
            return agent_mod.Prepared(self._job_id(url), url, None, "", Path("x"))

        def _apply(self, session, item):
            events.append("apply " + item.job_id[0])
            if item.job_id[0] == "a":
                raise HumanNeeded("captcha", "test")

    old = agent_mod.BrowserSession, agent_mod.JobrightDriver
    agent_mod.BrowserSession, agent_mod.JobrightDriver = Session, Driver
    try:
        store = SimpleNamespace(processed_ids=lambda: set(), get=lambda i: None,
                                upsert=lambda *a, **k: None)
        profile = SimpleNamespace(raw_md="")
        agent = Agent(SimpleNamespace(screenshot_dir=Path(".")), profile, "", store, limit=2)
        summary, both = agent.run(), events[:]
        events.clear()
        agent.limit = 1
        one, first = agent.run(), events[:]
        events.clear()
        store.get = lambda i: {"status": {"a": "blocked_login-wall", "b": "blocked_unknown-required-field"}.get(i[0], "new")}
        agent.run()                              # what failed before waits for its turn
    finally:
        agent_mod.BrowserSession, agent_mod.JobrightDriver = old
    assert summary["processed"] == 1, summary
    assert both == ["prepare a", "prepare b", "apply a", "apply b"], both
    assert one["processed"] == 0 and first == ["prepare a", "apply a"], first
    assert events == ["prepare b", "apply b"], events


def test_general_questions_cover_every_wording() -> None:
    """One "Relocate?" answer settles the ways forms ask it, and profile.md keeps the rest."""
    from app.about import answers, topics_of, write, yours
    from app.facts import relocation, work_permission
    from app.profile import parse_profile

    md = "# Profile\n\n## Contact\nName: Jane Test\nEmail: j@x.example\n\n## Work History\n- Built: things\n\n## Skills\nC\n"
    new = write(md, {"phone": "512-555-0100", "relocation": "Yes", "sponsorship": "No", "work_authorized": "Yes"})
    assert write(new, {}) == new and all(line in new.splitlines() for line in md.splitlines()), new
    assert answers(new)["phone"] == "512-555-0100" and answers(new)["relocation"] == "Yes", new
    changed = write(new, {"relocation": "No", "phone": ""})
    assert answers(changed)["relocation"] == "No" and not answers(changed)["phone"] and changed.count("relocate") == 1, changed

    yes, no = parse_profile(new), parse_profile(changed)
    torrance = ("Are you currently residing in or near Torrance, CA (Los Angeles County), or are you willing to "
                "relocate to this area for this position? (job at Andrenam)")
    for question in (torrance, "Relocate?", "Are you open to relocation?", "Would you be willing to move to Austin?",
                     "This role is in Boston. Are you able to relocate?"):
        assert relocation(question, yes) == "Yes" and topics_of(question) == {"relocation"}, question
    assert relocation("Are you open to relocation?", no) == "No" and relocation(torrance, no) == ""
    for question in ("Do you need relocation assistance?", "Can you start without relocating?", "Why do you want to relocate?",
                     "When could you relocate?", "Have you relocated before?"):
        assert relocation(question, yes) == "" and not topics_of(question), question
    visa = "Will you now or in the future require sponsorship (such as an H-1B visa) to work in the United States?"
    assert topics_of(visa) == {"sponsorship"} and work_permission(visa, yes) == "No"
    assert topics_of("Phone number") == {"phone"} and not topics_of("What is your gender?")

    # Studies come from the resume until you type something else.
    cv = "## Education\n**State University** \u2014 Sep 2024 - Present\nBASc, Robotics\n"
    assert answers(md, cv)["university"] == "State University" and answers(md, cv)["field of study"] == "Robotics"
    typed = write(md, {"university": "Other College"})
    assert answers(typed, cv)["university"] == "Other College" and answers(typed, cv)["degree"] == "BASc", typed
    person = "Are you a U.S. Person, defined as a U.S. Citizen, a lawful permament resident, or a protected individual under 8 U.S.C. 1324b(a)(3).?"
    assert topics_of(person) == topics_of("Are you a US citizen?") == {"us citizenship status"}
    for question, topic in (("Are you a citizen of an embargoed country?", "citizen of"), ("Are you at least 18 years of age?", "18 or older"),
                            ("Have you ever been convicted of a felony?", "criminal convictions")):
        assert topics_of(question) == {topic}, question
    assert not topics_of("What is your gender?")
    status = write(md, {"us citizenship status": "None of these", "sponsorship": "Yes"})
    assert answers(status)["us citizenship status"] == "None of these" and answers(status)["sponsorship"] == "Yes", status
    assert topics_of("School") == {"university"} and yours("What is your gender?") and yours("Discipline")
    assert not yours("Would you be willing to work at Initech, and why?") and not yours("First location preference:")


def test_jobs_are_read_from_the_resume() -> None:
    from app.history import Job, job_answer, jobs

    two_lines = """## Education
**State University** \u2014 Sep 2024 - Present
BASc, Engineering

## Experience
**Initech** \u2014 Sep 2025 - Jan 2026
Firmware Intern \u2013 Motor Control Team, Palo Alto, CA
- Wrote C.

**Solar Car Team** \u2014 Oct 2024 - Present
Firmware Developer, Waterloo, ON
- Tested it.

## Projects
**Robot** \u2014 GitHub, Feb 2025
- Arm
"""
    mine = jobs(two_lines)
    assert mine == [Job("Firmware Intern \u2013 Motor Control Team", "Initech", "Palo Alto, CA", "Sep 2025", "Jan 2026", "- Wrote C."),
                    Job("Firmware Developer", "Solar Car Team", "Waterloo, ON", "Oct 2024", "", "- Tested it.")], mine
    for one_line in ("### Acme - Firmware Engineer, Austin (June 2023 - Present)", "### Firmware Engineer - Acme, Austin (June 2023 - Present)"):
        got = jobs("## Work History\n" + one_line)[0]
        assert (got.title, got.company, got.location, got.end) == ("Firmware Engineer", "Acme", "Austin", ""), got
    assert jobs("## Experience\n**Foo** \u2014 2024 - 2025\nBar, Austin, TX") == []           # which is the employer?
    assert job_answer("Company", "Work Experience 2", mine) == ("Solar Car Team", True)
    assert job_answer("Job Title", "Reference 1", mine) == (None, False)
    assert job_answer("I currently work here", "Work Experience 1", mine) == (False, True)
    assert job_answer("Company", "Work Experience 3", mine) == (None, False)


def test_guesses_stay_harmless() -> None:
    """The AI may choose an office, never a visa status or an invented fact."""
    import json as js
    from types import SimpleNamespace

    from app.answers import norm
    from app.assist import Assistant
    from app.facts import PROTECTED

    for question in ("First location preference:", "Please confirm you are available for a Summer internship.",
                     "Do you have an active offer deadline we should be aware of?", "Tell us about your background"):
        assert not PROTECTED.search(norm(question)), question
    for question in ("Do you require visa sponsorship?", "Are you legally eligible to work here?", "Have you been convicted of a crime?",
                     "Phone", "Are you a US citizen?", "Gender", "I certify that this is accurate", "Have you previously worked at Initech?"):
        assert PROTECTED.search(norm(question)), question

    def ask(question, answer, line="choice", **more):
        ai = Assistant(SimpleNamespace(chat=lambda *a, **k: js.dumps({"q0": {"answer": answer, "from": line}})),
                       "## Experience\nFirmware Intern at Initech, Austin, TX (June 2023 - Present)")
        out = ai.answer([{"id": "q0", "question": question, "kind": "text", "required": True, **more}])
        return out.get("q0"), "q0" in ai.chosen

    own = "Firmware Intern at Initech, Austin, TX (June 2023 - Present)"
    assert ask("Who is your current or previous employer?", "Initech", own) == ("Initech", False)
    assert ask("Country where you reside", "United States", own, kind="one", options=["Canada", "United States"]) == ("United States", False)
    assert ask("First location preference", "seattle", kind="one", options=["Seattle", "Any"]) == ("Seattle", True)
    assert ask("Any offer deadline?", "No.") == ("No.", True)
    assert ask("Any offer deadline?", "Yes, Globex by March 3")[0] is None        # made up
    assert ask("Favourite team?", "Mars", kind="one", options=["A", "B"])[0] is None
    assert ask("Do you need visa sponsorship?", "No", kind="one", options=["Yes", "No"])[0] is None
    assert ask("Do you need visa sponsorship?", "No", "I need no visa", kind="one", options=["Yes", "No"])[0] is None
    assert ask("Preferred name", "None", required=False)[0] is None
    # A legal answer needs your own answer to that question, not just any line.
    mine = "Authorized to work in the US: Yes\nUS citizenship status: None of these"
    ai = Assistant(SimpleNamespace(chat=lambda *a, **k: js.dumps(reply)), mine)
    person = [{"id": "q0", "question": "Are you a U.S. Person?", "kind": "one", "options": ["Yes", "No"], "required": True}]
    for line, wanted in ((mine.split("\n")[0], {}), ("choice", {}), (mine.split("\n")[1], {"q0": "No"})):
        reply = {"q0": {"answer": "No", "from": line}}
        assert ai.answer(person) == wanted, line


def test_person_helps_with_apply_link() -> None:
    """When the app cannot find the employer's page, you click and it carries on."""
    from types import SimpleNamespace

    from playwright.sync_api import sync_playwright

    import app.web.jobright as jr

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        context.route("**/*", lambda route: route.fulfill(
            content_type="text/html",
            body="<div onclick=\"window.open('https://jobs.example.com/x')\">Go</div>"))
        session = SimpleNamespace(context=context, new_page=context.new_page,
                                  dump_debug=lambda *a: None)
        driver = jr.JobrightDriver(session, SimpleNamespace())
        driver.ask = True

        def person(message):
            driver.page.get_by_text("Go").click()
            driver.page.wait_for_timeout(1000)

        old = jr.pause_until_user_done, jr.interactive
        jr.pause_until_user_done, jr.interactive = person, lambda: True
        try:
            url = driver.resolve_apply_url("https://jobright.ai/jobs/info/" + "f" * 24)
        finally:
            jr.pause_until_user_done, jr.interactive = old
        assert url == "https://jobs.example.com/x", url
        browser.close()


def test_checks_that_it_was_sent() -> None:
    """Success, rejection and silence are told apart without asking you."""
    from playwright.sync_api import sync_playwright

    import app.web.confirm as confirm_mod
    from app.web.ats import _form_errors

    confirm_mod.WAIT_SECONDS = 7
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()

        def run(before: str, after: str, assistant=None):
            page.set_content(before)
            old = confirm_mod.page_text(page)
            page.set_content(after)
            return confirm_mod.check_sent(page, old, page.url, set(), _form_errors, assistant)[0]

        polite = "<p>Thank you for your interest in us.</p>"
        assert run(polite, polite) == "unknown", "old wording must not count"
        assert run("<form></form>", "<iframe srcdoc='<h1>Thanks for applying!</h1>'></iframe>") == "sent"
        assert run("<form></form>", "<form><input required aria-invalid=true aria-label=Phone></form>") == "not_sent"

        class Model:
            def __init__(self, quote):
                self.client, self.quote = self, quote

            def chat(self, *args, **kwargs):
                return json.dumps({"result": "sent", "evidence": self.quote})

        assert run("<p>x</p>", "<p>All done, we got it.</p>", Model("All done, we got it.")) == "sent"
        assert run("<p>x</p>", "<p>Hmm.</p>", Model("Your application arrived")) == "unknown"
        browser.close()
    confirm_mod.WAIT_SECONDS = 20


def test_never_twice() -> None:
    from app.applied import applied_before
    from app.db import JobStore
    from app.sources import find_posting

    home = Path(tempfile.mkdtemp())
    store = JobStore(home / "j.sqlite3")
    store.upsert("1", "u", company="Voyager Technologies, Inc.", title="Intern",
                 status="submitted_unconfirmed")
    store.upsert("2", "u", company="Initech", title="Intern", status="failed")
    store.upsert("3", "u", company="", title="Intern", status="sending")
    store.set_apply_url("3", "https://boards.greenhouse.io/x/jobs/1?utm=a")
    (home / "applied").mkdir()
    (home / "applied" / "Job Applications.csv").write_text(
        "Application Date,Company Name,Job Title\n1/1/26,Globex Corp,Dev\n", encoding="utf-8")
    folder = home / "applied"
    assert applied_before(store, folder, "Voyager")
    assert applied_before(store, folder, "Globex")
    assert applied_before(store, folder, "Other", "https://boards.greenhouse.io/x/jobs/1?utm=b")
    assert not applied_before(store, folder, "Initech"), "nothing was sent there"
    assert not applied_before(store, folder, "Esri")

    class Reply:
        def __init__(self, url):
            self.status_code = 200 if "lever.co/v0/postings/acmerobotics" in url else 404

        def json(self):
            return [{"text": "Firmware Intern (Summer 2027)", "applyUrl": "https://jobs.lever.co/a/1/apply"},
                    {"text": "Firmware Intern (Summer 2026)", "applyUrl": "https://jobs.lever.co/a/2/apply"}]

    get = lambda url, timeout: Reply(url)
    assert find_posting("Acme Robotics Inc", "Firmware Intern (Summer 2027)", get).endswith("/1/apply")
    assert find_posting("Acme Robotics", "Firmware Intern", get) == ""


def test_screenshot_falls_back_to_text() -> None:
    from app.llm import LLMClient

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            pictured = isinstance(body["messages"][-1]["content"], list)
            seen.append(pictured)
            self.send_response(400 if pictured else 200)
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode())

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = LLMClient(f"http://127.0.0.1:{server.server_port}/v1", "k", "blind-model")
    assert client.chat("s", "u", image=b"jpg") == "ok"
    assert client.chat("s", "u", image=b"jpg") == "ok"
    assert seen == [True, False, False], seen
    server.shutdown()


def test_skip_past_employers() -> None:
    from app.exclude import past_employers, worked_there
    md = ("## Experience\n### Intern - Tesla, Palo Alto (2026)\n### DSP Intern - Nokia, Kanata\n"
          "## Projects\n### Google Maps clone\n## Skip Companies\n- Acme Inc, Globex\n")
    e = past_employers(md)
    for name in ("Tesla", "Nokia Corporation", "Acme", "Globex"):
        assert worked_there(name, e), name
    for name in ("Google", "Leonardo DRS", "Tes", ""):
        assert not worked_there(name, e), name


JOB_AD = """<h1>Firmware Intern</h1>
<form class=box onsubmit="window.alerted=1; return false"><p>Sign up for job alerts</p>
<input type=email aria-label="Enter Email address (Required)" required><button>Submit</button></form>
<button type=button onclick="location.href='/form'">Apply now</button>"""

BOXES = """<form method=post action=/send>
<label>First Name <input name=first required></label><label>Last Name <input name=last required></label>
<label>Email <input type=email name=email required></label>
<div role=group aria-labelledby=r aria-required=true><div id=r>Resume/CV*</div>
<input type=file id=resume><label for=resume>Attach</label></div>
<div role=group aria-labelledby=t aria-required=true><div id=t>Undergraduate transcript*</div>
<input type=file id=question_1><label for=question_1>Attach</label></div>
<fieldset aria-required=true><legend>Which single office interests you most? *</legend>
<input type=checkbox name="office[]" id=o1><label for=o1>Austin, TX</label>
<input type=checkbox name="office[]" id=o2><label for=o2>Boston, MA</label></fieldset>
<fieldset><legend>Are you a citizen of an embargoed country? *</legend>
<input type=radio name=emb id=e1 required><label for=e1>Yes</label>
<input type=radio name=emb id=e2><label for=e2>No</label></fieldset>
<div class=select__control><label for=hear>How did you hear about us?*</label>
<span id=chosen></span><input id=hear role=combobox aria-required=true aria-controls=list></div>
<div id=list></div>
<button>Submit Application</button></form>
<script>
const box = document.getElementById('hear'), list = document.getElementById('list');
box.addEventListener('click', () => { list.innerHTML = '';
  for (const t of ['Job board', 'Referral']) { const o = document.createElement('div');
    o.setAttribute('role', 'option'); o.textContent = t;
    o.onclick = () => { document.getElementById('chosen').innerHTML =
      '<span class=select__single-value>' + t + '</span>'; list.innerHTML = ''; };
    list.appendChild(o); } });
box.addEventListener('blur', () => setTimeout(() => list.innerHTML = '', 200));
</script>"""

PLAIN_PROFILE = ("# Profile\n## Contact\nName: Jane Test\nEmail: jane@test.example\n"
                 "## Work Authorization\nAuthorized to work in the US: No\n"
                 "Requires sponsorship: Yes\n## Standard Q&A\nWilling to relocate: Yes\n")


def _fixture_page(pw, pages: dict, sent: list):
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page()

    def serve(route):
        if route.request.method == "POST":
            sent.append(route.request.url)
            return route.fulfill(content_type="text/html", body="<h1>Thank you for applying</h1>")
        path = "/" + route.request.url.split("/", 3)[-1]
        route.fulfill(content_type="text/html; charset=utf-8", body=pages.get(path, "gone"))

    page.context.route("**/*", serve)
    return browser, page


def test_job_alert_box_is_not_the_application() -> None:
    from app.profile import parse_profile
    from app.web.ats import apply_to_job
    from playwright.sync_api import sync_playwright

    tmp = Path(globals()["_SMOKE_TMP"])
    resume = tmp / "r.pdf"
    resume.write_bytes(b"%PDF-1.4 fake\n")
    sent, pressed = [], []
    form = ('<form method=post action=/send><input name=first aria-label="First Name" required>'
            '<input name=last aria-label="Last Name" required><input type=email aria-label=Email required>'
            '<input type=file aria-label=Resume required><button>Submit Application</button></form>')
    with sync_playwright() as pw:
        browser, page = _fixture_page(pw, {"/job": JOB_AD, "/form": form}, sent)
        page.goto("https://ad.test/job")
        result = apply_to_job(page, parse_profile(PLAIN_PROFILE), str(resume), auto=True,
                              confirm_submit=lambda _p: True, before_send=lambda: pressed.append(1))
        browser.close()
    assert result.submitted and len(sent) == 1 and len(pressed) == 1, (result, sent, pressed)
    assert not any("Enter Email" in line for line in result.filled), result.filled

    # An ad with nothing to fill and no form behind the button: never "sent".
    from app.human import HumanNeeded
    pressed.clear()
    with sync_playwright() as pw:
        browser, page = _fixture_page(pw, {"/job": "<h1>Job</h1><button>Apply now</button>"}, sent)
        page.goto("https://ad.test/job")
        try:
            apply_to_job(page, parse_profile(PLAIN_PROFILE), str(resume), auto=True,
                         confirm_submit=lambda _p: True, before_send=lambda: pressed.append(1))
            raise AssertionError("an advert was treated as an application")
        except HumanNeeded as exc:
            assert exc.reason == "unknown_page", exc.reason
        browser.close()
    assert not pressed


def test_questions_are_asked_once() -> None:
    import json

    from app.answers import AnswerBook
    from app.assist import Assistant
    from app.human import HumanNeeded
    from app.profile import parse_profile
    from app.web.ats import apply_to_job
    from playwright.sync_api import sync_playwright

    tmp = Path(globals()["_SMOKE_TMP"])
    resume, transcript = tmp / "r.pdf", tmp / "transcript.pdf"
    resume.write_bytes(b"%PDF-1.4 resume\n")
    transcript.write_bytes(b"%PDF-1.4 transcript\n")
    book = AnswerBook(tmp / "answers.json")
    profile = parse_profile(PLAIN_PROFILE)

    class Eager:                         # an AI that answers whatever it is shown
        def chat(self, system, user, **_):
            questions = json.loads(user.split("QUESTIONS:\n", 1)[1]) if "QUESTIONS:" in user else []
            return json.dumps({q["id"]: {"answer": (q.get("options") or ["No"])[0], "from": "choice"} for q in questions}) if questions else "NONE"

    # With the AI, harmless questions get a sensible choice. The legal one is still yours.
    other = AnswerBook(tmp / "answers-ai.json")
    with sync_playwright() as pw:
        browser, page = _fixture_page(pw, {"/form": BOXES}, [])
        page.goto("https://ats.test/form")
        try:
            apply_to_job(page, profile, str(resume), auto=True, confirm_submit=lambda _p: True, book=other,
                         company="Acme", transcript=transcript, assistant=Assistant(Eager(), PLAIN_PROFILE))
            raise AssertionError("answered a legal question by itself")
        except HumanNeeded as exc:
            assert exc.reason == "unknown_required_field", exc.reason
        browser.close()
    assert [q["question"].split("?")[0] for q in other.pending()] == ["Are you a citizen of an embargoed country"], other.pending()

    with sync_playwright() as pw:
        browser, page = _fixture_page(pw, {"/form": BOXES}, [])
        page.goto("https://ats.test/form")
        try:
            apply_to_job(page, profile, str(resume), auto=True, confirm_submit=lambda _p: True,
                         book=book, company="Acme", transcript=transcript)
            raise AssertionError("sent without the answers")
        except HumanNeeded as exc:
            assert exc.reason == "unknown_required_field", exc.reason
        browser.close()
    asked = {q["question"].split("?")[0]: q for q in book.pending()}
    assert set(asked) == {"Which single office interests you most",
                          "Are you a citizen of an embargoed country",
                          "How did you hear about us"}, asked
    office = asked["Which single office interests you most"]
    assert office["multi"] and office["options"] == ["Austin, TX", "Boston, MA"], office
    book.set_answers({office["key"]: ["Boston, MA"],
                      asked["Are you a citizen of an embargoed country"]["key"]: "No",
                      asked["How did you hear about us"]["key"]: "Job board"})

    sent: list = []
    with sync_playwright() as pw:
        browser, page = _fixture_page(pw, {"/form": BOXES}, sent)
        page.goto("https://ats.test/form")
        seen = {}

        def look(_prompt):
            seen.update(page.evaluate("""() => ({
                offices: [o1.checked, o2.checked], embargo: [e1.checked, e2.checked],
                heard: document.getElementById('chosen').innerText,
                files: [resume.files[0].name, question_1.files[0].name]})"""))
            return False

        apply_to_job(page, profile, str(resume), auto=False, confirm_submit=look,
                     book=book, company="Acme", transcript=transcript)
        browser.close()
    assert seen == {"offices": [False, True], "embargo": [False, True], "heard": "Job board",
                    "files": ["r.pdf", "transcript.pdf"]}, seen
    assert not sent and not book.pending()


def test_captcha_is_left_for_the_person() -> None:
    from app.human import HumanNeeded
    from app.profile import parse_profile
    from app.web import ats
    from playwright.sync_api import sync_playwright

    tmp = Path(globals()["_SMOKE_TMP"])
    resume = tmp / "r.pdf"
    resume.write_bytes(b"%PDF-1.4 fake\n")
    form = ('<form method=post action=/send><input name=first aria-label="First Name" required>'
            '<input name=last aria-label="Last Name" required><input type=email aria-label=Email required>'
            '<input type=file aria-label=Resume required>'
            '<div class=g-recaptcha style="width:300px;height:78px">box'
            '<textarea name=g-recaptcha-response style="display:none"></textarea></div>'
            '<button>Submit Application</button></form>')
    keep = ats.interactive, ats.pause_until_user_done
    for person_there in (False, True):
        sent, asked = [], []
        with sync_playwright() as pw:
            browser, page = _fixture_page(pw, {"/form": form}, sent)
            page.goto("https://ats.test/form")

            def tick(message):                    # the person ticks the box
                asked.append(page.input_value("input[name=first]"))
                page.evaluate("() => document.querySelector('[name=g-recaptcha-response]').value = 'ok'")

            ats.interactive, ats.pause_until_user_done = (lambda: person_there), tick
            try:
                result = ats.apply_to_job(page, parse_profile(PLAIN_PROFILE), str(resume),
                                          auto=not person_there, confirm_submit=lambda _p: True)
                assert person_there and result.submitted and len(sent) == 1, (result, sent)
                assert asked == ["Jane"], asked     # asked once, with the form already filled
            except HumanNeeded as exc:
                assert not person_there and exc.reason == "captcha" and not sent, (exc.reason, sent)
            finally:
                ats.interactive, ats.pause_until_user_done = keep
            browser.close()


def test_facts() -> None:
    from app.facts import gpa_option, profile_may_answer_authorization, term_option
    from app.web.ats import choose_select_option

    ranges = ["2.4 or below", "2.5 - 2.7 (out of 4.0)", "3.4 - 3.5 (out of 4.0)",
              "3.6 or above (out of 4.0)"]
    assert gpa_option(ranges, 2.0) == ranges[0] and gpa_option(ranges, 3.5) == ranges[2]
    assert gpa_option(ranges, 3.9) == ranges[3]
    terms = ["Earlier than Fall 2026", "Spring 2027", "Summer 2028 or later"]
    assert term_option(terms, 2029, 4) == terms[2] and term_option(terms, 2027, 5) == terms[1]
    assert term_option(terms, 2026, 5) == terms[0] and term_option(terms, 2028, 4) == ""
    assert choose_select_option(["None of the above", "Not applicable"], "No", None) == ""
    assert choose_select_option(["No", "Yes - I work there"], "No", None) == "No"
    assert profile_may_answer_authorization("Are you authorized to work in the United States?")
    from app.web.ats import Item, _saved_as
    here = Item("select", "Are you authorized to work in the country in which you are applying?", {}, True)
    assert _saved_as(here, "Acme") != _saved_as(here, "Globex")
    plain = Item("text", "How did you hear about us?", {}, True)
    assert _saved_as(plain, "Acme") == _saved_as(plain, "Globex")
    for other in ("Are you authorized to work in Canada?",
                  "Are you authorized to work in the country in which you are applying?"):
        assert not profile_may_answer_authorization(other), other


def test_ats_autofill_fixture() -> None:
    """Runs the real autofill engine against a local file:// fixture."""
    tmp = Path(globals()["_SMOKE_TMP"])
    from app.profile import parse_profile
    from app.web.ats import apply_to_job
    from playwright.sync_api import sync_playwright

    fixture = PROJECT_ROOT / "tests" / "fixtures" / "ats_sample.html"
    profile = parse_profile(
        "# Profile\n## Contact\nName: Jane Test\nFirst name: Jane\n"
        "Last name: Test\nEmail: jane@test.example\nPhone: 555-0100\n"
        "Location: Austin, TX\nLinkedIn: https://linkedin.com/in/janetest\n"
        "Website: https://janetest.example\n"
        "## Work Authorization\nAuthorized to work in the US: Yes\n"
        "Requires sponsorship: No\n"
        "## Standard Q&A\nYears of experience: 7\n"
        "Expected salary: $150,000\nWilling to relocate: No\n"
        "Earliest start date: Two weeks\n"
        "Why do you want to work here: I admire the mission of "
        "test.example and this role fits my background\n"
    )
    resume_pdf = tmp / "fixture-resume.pdf"
    resume_pdf.write_bytes(b"%PDF-1.4 fake for fixture upload test\n")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(fixture.as_uri())
        result = apply_to_job(
            page, profile, str(resume_pdf), auto=False,
            confirm_submit=lambda _p: False,  # dry run: never submit
        )
        # Verify fill state in the DOM.
        values = page.evaluate(
            """() => {
                const v = id => (document.getElementById(id) || {}).value || '';
                return {
                    first: v('first_name'), last: v('last_name'),
                    email: v('email'), phone: v('phone'),
                    linkedin: v('linkedin'), years: v('years'),
                    auth: v('auth_select'), sponsor: [...document.getElementsByName('sponsor')]
                        .filter(r => r.checked).map(r => r.value)[0] || '',
                    reloc: v('relocation'),
                    resume: (document.getElementById('resume_file') || {files: []}).files.length,
                    consent: (document.getElementById('consent') || {}).checked,
                    marketing: (document.getElementById('marketing') || {}).checked,
                    why: v('why'),
                };
            }"""
        )
        browser.close()

    assert values["first"] == "Jane", values
    assert values["last"] == "Test", values
    assert values["email"] == "jane@test.example", values
    assert values["phone"] == "555-0100", values
    assert "janetest" in values["linkedin"], values
    assert values["years"] == "7", values
    assert values["auth"].lower().startswith("yes"), values
    assert values["sponsor"] == "no", values
    assert values["reloc"].lower().startswith("no"), values
    assert values["resume"] == 1, "resume not uploaded"
    assert values["consent"] is True, "consent checkbox should be checked"
    assert values["marketing"] is False, "marketing checkbox must stay unchecked"
    assert "test.example" in values["why"], values
    assert result.declined is True and result.submitted is False


if __name__ == "__main__":
    print("jobright-applier smoke test")
    check("imports", test_imports)
    check("config + platformdirs dirs", test_config_and_dirs)
    check("profile.md parsing", test_profile_parsing)
    check("sqlite store", test_sqlite_store)
    check("llm retry/backoff (local stub)", test_llm_retry_backoff)
    check("llm adapts to any provider (picky stub)", test_llm_any_provider_adapts)
    check("llm key env names + local no-key", test_llm_key_env_names)
    check("markdown -> html", test_markdown_to_html)
    check("resume PDF via Chromium", test_pdf_generation)
    check("resume PDF while a browser session is open", test_pdf_while_browser_session_open)
    check("new tab, popups, AI answers", test_new_tab_popups_and_ai_answers)
    check("autopilot cannot send", test_autopilot_cannot_send)
    check("run continues and prepares ahead", test_run_keeps_going_and_prepares_ahead)
    check("you help with a stubborn apply button", test_person_helps_with_apply_link)
    check("checks that it was sent", test_checks_that_it_was_sent)
    check("never applies twice", test_never_twice)
    check("screenshot falls back to text", test_screenshot_falls_back_to_text)
    check("skip past employers", test_skip_past_employers)
    check("ATS autofill on local fixture", test_ats_autofill_fixture)
    check("job-alert box is not the application", test_job_alert_box_is_not_the_application)
    check("questions are asked once, never guessed", test_questions_are_asked_once)
    check("GPA ranges, terms, yes/no choices", test_facts)
    check("a CAPTCHA is left for the person", test_captcha_is_left_for_the_person)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)
    sys.exit(0)
