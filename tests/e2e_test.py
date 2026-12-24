#!/usr/bin/env python3
"""Whole run, start to finish, with the real app code against stand-in sites:
a fake Jobright feed, fake employer pages and a fake AI. Nothing leaves this
computer."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SENT: list[str] = []
JOBS = {  # id: (company, how Jobright exposes the employer page, employer path)
    "a" * 24: ("Tesla", "data", "https://www.tesla.com/careers/1"),
    "b" * 24: ("", "data", "https://www.tesla.com/careers/2"),
    "c" * 24: ("Nokia Networks", "data", "https://nokia.example.com/3"),
    "d" * 24: ("Acme Robotics", "data", "https://acme.example.com/form"),
    "e" * 24: ("Globex", "button", "https://globex.example.com/landing"),
    "f" * 24: ("Acme Robotics Inc", "data", "https://acme.example.com/other-role"),
}
# The address it is sent to says which file went along.
FORM = """<h1>Apply</h1><form method=post action=/send onsubmit="this.action='/send?file='+encodeURIComponent(this.resume.files[0].name)">
<label>First name <input name=first required></label>
<label>Last name <input name=last required></label>
<label>Email <input type=email name=email required></label>
<label>Resume <input type=file name=resume required></label>
<button>Submit Application</button></form>"""


def jobright(path: str) -> str:
    if "/jobs/info/" not in path:
        return "".join(f'<a href="/jobs/info/{j}">{j}</a> ' for j in JOBS)
    company, how, url = JOBS[path.rsplit("/", 1)[-1]]
    data = {"props": {"pageProps": {"logined": True, "dataSource":
            {"applyLink": url} if how == "data" else {}}}}
    button = f"<button onclick=\"window.open('{url}')\">APPLY NOW</button>"
    return (f"<main><h1>Firmware Intern</h1><h2>{company} \u00b7 1h ago</h2>"
            f"<p>{company} is hiring a firmware intern.</p><h3>Responsibilities</h3>"
            f"<p>{'Write embedded C. ' * 20}</p>{button}</main>"
            f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>')


class AI(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        body = json.dumps({"choices": [{"message": {
            "content": "# Jane Test\n\n## Experience\n\n- Wrote firmware."}}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


def serve_fake_sites(route):
    request = route.request
    url = request.url
    if request.method == "POST":
        SENT.append(url)
        return route.fulfill(content_type="text/html", body="<h1>Thank you for applying</h1>")
    if "jobright.ai" in url:
        body = jobright(url.split("?")[0])
    elif url.endswith("/landing"):
        body = "<h1>Firmware Intern</h1><a href=/form>Apply now</a>"
    else:
        body = FORM
    route.fulfill(content_type="text/html; charset=utf-8", body=body)


def main() -> int:
    server = HTTPServer(("127.0.0.1", 0), AI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    home = Path(tempfile.mkdtemp())
    os.environ.update(DATA_DIR=str(home), HEADLESS="true", LLM_API_KEY="test", MODEL="fake",
                      LLM_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1")

    from app import own_resume
    from app.agent import JobAgent
    from app.config import Settings
    from app.db import JobStore
    from app.profile import load_base_resume, load_profile
    from app.web.browser import BrowserSession

    enter = BrowserSession.__enter__

    def with_fake_sites(self):
        session = enter(self)
        session.context.route("**/*", serve_fake_sites)
        return session

    BrowserSession.__enter__ = with_fake_sites

    (home / "profile.md").write_text(
        "# Profile\n\n## Contact\n- First Name: Jane\n- Last Name: Test\n"
        "- Email: jane@test.example\n", encoding="utf-8")
    (home / "resume.md").write_text(
        "# Jane Test\n\n## Experience\n\n### Intern - Tesla, Palo Alto\n\n"
        "### Intern - Nokia, Kanata\n\n## Skills\n\n" + "- Embedded C firmware\n" * 12,
        encoding="utf-8")

    own_resume.folder, own_resume.mode = lambda: home / "my_resume", lambda: "ai"
    settings = Settings.load()
    settings.ensure_dirs()
    store = JobStore(settings.db_file)
    summary = JobAgent(settings, load_profile(home / "profile.md"),
                       load_base_resume(home / "resume.md"), store,
                       auto=True, limit=6).run()
    rows = {r["job_id"][0]: r["status"] for r in store.recent(10)}
    print("\nRESULT", summary, rows, "sent:", SENT)
    expected = {"a": "skipped_worked_there", "b": "skipped_worked_there",
                "c": "skipped_worked_there", "d": "submitted", "e": "submitted",
                "f": "skipped_duplicate"}
    ok = rows == expected and len(SENT) == 2 and not any("tesla" in u for u in SENT)

    # The same with your own file: sent as it is, under its own name, and none is written by the AI.
    made = set(settings.resume_dir.iterdir())
    assert own_resume.save("../My CV.txt", b"x") and own_resume.save("cv.pdf", b"not a pdf")
    assert own_resume.save("Old.docx", b"PKold") == "" and own_resume.save("Jane Test CV.pdf", b"%PDF-1.4 my own words") == ""
    assert [p.name for p in own_resume.folder().iterdir()] == ["Jane Test CV.pdf"]
    own_resume.mode = lambda: "own"
    other = JobStore(home / "own.sqlite3")
    del SENT[:]
    for old in (settings.data_dir / "applied", settings.data_dir / "applied.json"):
        old.rename(old.with_name("moved-" + old.name)) if old.exists() else None
    JobAgent(settings, load_profile(home / "profile.md"), load_base_resume(home / "resume.md"), other, auto=True, limit=1).run()
    paths = [Path(r["resume_path"]).name for r in other.recent(10) if r["status"].startswith("submitted")]
    print("OWN FILE", paths, SENT, "new resumes:", set(settings.resume_dir.iterdir()) - made)
    ok = ok and paths == ["Jane Test CV.pdf"] and [u.split("?file=")[-1] for u in SENT] == ["Jane%20Test%20CV.pdf"] and set(settings.resume_dir.iterdir()) == made
    print("END TO END:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
