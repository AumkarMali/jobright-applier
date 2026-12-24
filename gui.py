#!/usr/bin/env python3
"""Friendly local GUI for jobright-applier.

    python gui.py            (opens http://127.0.0.1:8765 in your browser)

Standard library only (plus platformdirs / python-dotenv, already required by
the app). It starts the normal `main.py` as a child process, streams its
output to the page, and turns the terminal questions into buttons.

Safety: the server only listens on 127.0.0.1, every request needs a random
per-launch token, and the Host header is checked (blocks DNS-rebinding).
Your API key is never sent back to the page (only the last 4 characters).
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import platformdirs
import requests
from dotenv import dotenv_values

SOURCE_DIR = Path(__file__).resolve().parent
if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(SOURCE_DIR))

from app import VERSION  # noqa: E402
from app.answers import FILE_NAME as ANSWERS_FILE, AnswerBook  # noqa: E402
from app import about, exclude, own_resume  # noqa: E402
from app.facts import usable  # noqa: E402
from app.autofill_profile import build as build_profile, extract_text  # noqa: E402
from app.paths import FROZEN, default_browsers_path, ensure_home, installed_browsers, resource_dir  # noqa: E402

PROJECT_DIR = ensure_home()   # project folder from source, config folder when installed
ENV_FILE = PROJECT_DIR / ".env"
ENV_EXAMPLE = resource_dir() / ".env.example"
TOKEN = secrets.token_urlsafe(24)
MAX_LINES = 5000
DEFAULT_MODEL = "z-ai/glm-5.3-flash"
DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"


from app.llm import LLMClient, LLMError, is_local_url  # noqa: E402


# --------------------------------------------------------------------------- #
# Settings (read straight from .env so edits apply without restarting the GUI)
# --------------------------------------------------------------------------- #
def env_values() -> dict:
    try:
        return {k: (v or "") for k, v in dotenv_values(ENV_FILE).items()}
    except OSError:
        return {}


def data_dir() -> Path:
    override = (env_values().get("DATA_DIR") or os.getenv("DATA_DIR") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path(platformdirs.user_data_dir("jobright-applier", appauthor=False)).resolve()


def login_file() -> Path:
    return PROJECT_DIR / "jobright_login.json"


def saved_login() -> tuple[str, str] | None:
    try:
        data = json.loads(login_file().read_text(encoding="utf-8"))
        return (data["email"], data["password"]) if data["email"] and data["password"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_login(login: tuple[str, str] | None) -> None:
    """Keep the Jobright login for next time, readable only by you; None forgets it."""
    path = login_file()
    path.unlink(missing_ok=True)
    if login:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"email": login[0], "password": login[1]}, handle)


def project_file(env_name: str, default: str) -> Path:
    raw = Path((env_values().get(env_name) or default).strip() or default).expanduser()
    return raw.resolve() if raw.is_absolute() else (PROJECT_DIR / raw).resolve()


def set_env_value(key: str, value: str) -> None:
    """Set KEY=value in .env, keeping every other line as it is."""
    if not re.fullmatch(r"[A-Za-z0-9_]+", key) or "\n" in value or "\r" in value:
        raise ValueError("bad setting")
    if ENV_FILE.exists():
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    elif ENV_EXAMPLE.exists():
        lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    else:
        lines = []
    out, done = [], False
    for line in lines:
        if re.match(rf"^\s*{re.escape(key)}\s*=", line):
            if not done:
                out.append(f"{key}={value}")
                done = True
            continue
        out.append(line)
    if not done:
        out.append(f"{key}={value}")
    tmp = ENV_FILE.with_suffix(".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, ENV_FILE)


def mask(key: str) -> str:
    return ("\u2022" * 8 + key[-4:]) if len(key) > 8 else ""


def saved_key() -> str:
    """LLM_API_KEY, or the old NVIDIA_API_KEY when LLM_API_KEY is not in .env."""
    env = env_values()
    if "LLM_API_KEY" in env:
        return env["LLM_API_KEY"].strip()
    return env.get("NVIDIA_API_KEY", "").strip()


def saved_base_url() -> str:
    return (env_values().get("LLM_BASE_URL", "").strip() or DEFAULT_BASE_URL).rstrip("/")


def saved_model() -> str:
    return env_values().get("MODEL", "").strip() or DEFAULT_MODEL


def saved_effort() -> str | None:
    raw = env_values().get("REASONING_EFFORT")
    return None if raw is None else raw.strip()


def clean_key(raw: object) -> str:
    return str(raw or "").strip().strip("\"'").rstrip("\\").strip()


def scrub(text: str, *secrets_: str) -> str:
    for s in secrets_:
        if s and len(s) > 6:
            text = text.replace(s, "[hidden]")
    return text


def resolve_key(base_url: str, provided: str) -> str:
    """Key typed in the form, else the saved one (only for the saved service)."""
    if provided:
        return provided
    return saved_key() if base_url.rstrip("/") == saved_base_url() else ""


def fetch_models(base_url: str, key: str) -> list[str]:
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        r = requests.get(base_url.rstrip("/") + "/models", headers=headers, timeout=20)
    except requests.RequestException as exc:
        raise ValueError(f"Could not reach that address ({exc.__class__.__name__}).") from exc
    if r.status_code in (401, 403):
        raise ValueError("The provider rejected the key. Check it belongs to this provider.")
    if r.status_code != 200:
        raise ValueError(f"That service did not give a model list (HTTP {r.status_code}). "
                         "You can still type a model name yourself.")
    try:
        data = r.json()
    except ValueError as exc:
        raise ValueError("That address did not answer like an AI service.") from exc
    items = data.get("data") if isinstance(data, dict) else data
    if items is None and isinstance(data, dict):
        items = data.get("models")
    ids = set()
    for m in items or []:
        if isinstance(m, dict):
            name = str(m.get("id") or m.get("name") or "")
            ids.add(name[len("models/"):] if name.startswith("models/") else name)
    ids.discard("")
    return sorted(ids)[:800]


def run_test(base_url: str, model: str, key: str) -> dict:
    client = LLMClient(base_url, key, model, timeout=90, max_retries=0,
                       backoff_base=1.0, reasoning_effort=saved_effort())
    started = time.time()
    try:
        reply = client.chat("You are a connection test.", "Reply with the single word: ok")
    except LLMError as exc:
        msg = scrub(str(exc), key)
        if "Timeout" in msg:
            msg = ("No answer after 90 seconds. Free services often queue requests "
                   "when they are busy. Try again, pick a different model, or use "
                   "another provider.")
        return {"ok": False, "error": msg}
    return {"ok": True, "seconds": round(time.time() - started, 1),
            "reply": scrub(reply.strip(), key)[:80]}


# --------------------------------------------------------------------------- #
# Child process runner
# --------------------------------------------------------------------------- #
class Runner:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.kind = ""
        self.auto = False
        self.lines: list[str] = []
        self.dropped = 0
        self.prompt: dict | None = None
        self.exit_code: int | None = None
        self.started_at = 0.0

    # -- state ---------------------------------------------------------------
    def running(self) -> bool:
        return self.proc is not None and self.exit_code is None

    def status(self) -> str:
        if self.proc is None:
            return "idle"
        if self.exit_code is None:
            return "waiting" if self.prompt else "running"
        return "done" if self.exit_code == 0 else "failed"

    # -- control -------------------------------------------------------------
    def start(self, kind: str, limit: int, auto: bool,
              login: tuple[str, str] | None = None) -> None:
        with self.lock:
            if self.running():
                raise RuntimeError("Something is already running.")
            if kind == "install":
                cmd = ([sys.executable, "--install-browser"] if FROZEN else
                       [sys.executable, "-m", "playwright", "install", "chromium"])
            else:
                # Installed app: run ourselves again in worker mode (see launcher.py).
                cmd = ([sys.executable, "--worker"] if FROZEN else
                       [sys.executable, "-u", "main.py"])
                if kind == "browse":
                    cmd.append("--browse")
                elif kind == "login":
                    cmd.append("--login")
                else:
                    cmd += ["--limit", str(max(1, min(limit, 25)))]
                    if auto:
                        cmd.append("--auto")
            env = dict(os.environ)
            env.update(APPLIER_GUI="1", PYTHONUNBUFFERED="1",
                       PYTHONIOENCODING="utf-8", HEADLESS="false")
            login = login or saved_login()
            if kind != "install" and login:
                # In the child's environment, never on its command line.
                env["JOBRIGHT_EMAIL"], env["JOBRIGHT_PASSWORD"] = login
            self.kind, self.auto = kind, auto
            self.lines, self.dropped, self.prompt = [], 0, None
            self.exit_code = None
            self.started_at = time.time()
            self.proc = subprocess.Popen(
                cmd, cwd=str(PROJECT_DIR), env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace", bufsize=1,
            )
            threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()

    def _clean(self, line: str) -> str:
        return scrub(line, saved_key())

    def _add(self, line: str) -> None:
        self.lines.append(line)
        if len(self.lines) > MAX_LINES:
            cut = len(self.lines) - MAX_LINES
            del self.lines[:cut]
            self.dropped += cut

    def _reader(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = self._clean(raw.rstrip("\r\n"))
            with self.lock:
                if line.startswith("@@PROMPT "):
                    try:
                        data = json.loads(line[len("@@PROMPT "):])
                        self.prompt = {"kind": data.get("kind", "pause"),
                                       "text": str(data.get("text", "")),
                                       "id": secrets.token_hex(4)}
                    except ValueError:
                        pass
                else:
                    self._add(line)
        code = proc.wait()
        with self.lock:
            if proc is self.proc:
                self.exit_code = code
                self.prompt = None
                if self.kind == "login" and code == 0:
                    self._mark_login()
                if self.kind == "install":
                    BROWSER.invalidate()

    def _mark_login(self) -> None:
        try:
            d = data_dir()
            d.mkdir(parents=True, exist_ok=True)
            (d / "gui_state.json").write_text(
                json.dumps({"jobright_login_saved": True, "at": time.time()}),
                encoding="utf-8")
        except OSError:
            pass

    def answer(self, text: str) -> None:
        with self.lock:
            if not (self.proc and self.prompt and self.exit_code is None):
                return
            self.prompt = None
            try:
                assert self.proc.stdin is not None
                self.proc.stdin.write(text.strip() + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def stop(self) -> None:
        with self.lock:
            proc = self.proc
            if not proc or self.exit_code is not None:
                return
            try:
                if os.name == "posix":
                    proc.send_signal(signal.SIGINT)  # app closes the browser cleanly
                else:
                    proc.terminate()
            except OSError:
                return
        threading.Timer(10, lambda: proc.poll() is None and proc.kill()).start()


RUNNER = Runner()
LAST_SEEN = [time.time()]      # last time a page asked for state
SERVER: list = []              # the running server, so Quit can stop it
IDLE_EXIT_SECONDS = 180        # installed app exits this long after its tab closes


def request_quit() -> None:
    RUNNER.stop()
    time.sleep(0.4)
    if SERVER:
        SERVER[0].shutdown()


def idle_watchdog() -> None:
    """Installed app has no terminal to Ctrl+C: leave when the tab is gone."""
    while True:
        time.sleep(10)
        if RUNNER.running():
            LAST_SEEN[0] = time.time()
        elif time.time() - LAST_SEEN[0] > IDLE_EXIT_SECONDS:
            request_quit()
            return


# --------------------------------------------------------------------------- #
# Data helpers
# --------------------------------------------------------------------------- #
def login_saved() -> bool:
    try:
        return bool(json.loads((data_dir() / "gui_state.json").read_text("utf-8"))
                    .get("jobright_login_saved"))
    except (OSError, ValueError):
        return False


class BrowserCheck:
    """Is the Chromium that Playwright needs downloaded? (cached, no process spawn)"""

    def __init__(self) -> None:
        self._ok = False
        self._checked = 0.0

    def invalidate(self) -> None:
        self._checked = 0.0

    @staticmethod
    def _compute() -> bool:
        try:
            import playwright
            root = Path(playwright.__file__).resolve().parent
            info = json.loads((root / "driver" / "package" / "browsers.json").read_text("utf-8"))
            rev = next(b["revision"] for b in info["browsers"] if b["name"] == "chromium")
        except (OSError, ValueError, StopIteration, KeyError, ImportError):
            return True  # cannot tell, so do not nag; the run itself reports it
        custom = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
        if custom == "0":
            return True
        if custom:
            base = Path(custom).expanduser()
        else:
            base = default_browsers_path()
        return (base / f"chromium-{rev}" / "INSTALLATION_COMPLETE").is_file() or bool(installed_browsers())

    def ok(self) -> bool:
        now = time.time()
        if self._ok:
            return True  # once present, assume it stays
        if now - self._checked > 5:
            self._ok = self._compute()
            self._checked = now
        return self._ok


BROWSER = BrowserCheck()


def check_profile() -> tuple[bool, str]:
    try:
        from app.profile import load_profile
        load_profile(project_file("PROFILE_FILE", "profile.md"))
        return True, ""
    except Exception as exc:  # noqa: BLE001 - show whatever the parser says
        return False, str(exc)


def check_resume() -> tuple[bool, str]:
    try:
        from app.profile import load_base_resume
        load_base_resume(project_file("BASE_RESUME_FILE", "base_resume.md"))
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def read_jobs(limit: int = 50) -> list[dict]:
    db = data_dir() / "jobs.sqlite3"
    if not db.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT job_id,url,company,title,status,timestamp,updated_at,error,resume_path "
            "FROM jobs ORDER BY COALESCE(updated_at, timestamp) DESC LIMIT ?", (limit,)
        ).fetchall()
        conn.close()
    except sqlite3.Error:
        return []
    resumes = (data_dir() / "resumes").resolve()
    out = []
    for r in rows:
        d = dict(r)
        rp = d.pop("resume_path", "") or ""
        d["resume"] = ""
        try:
            pr = Path(rp).resolve()
            if rp and pr.is_file() and resumes in pr.parents:
                d["resume"] = pr.name
        except OSError:
            pass
        out.append(d)
    return out


def forget_job(job_id: str) -> bool:
    db = data_dir() / "jobs.sqlite3"
    if not db.exists():
        return False
    conn = sqlite3.connect(str(db))
    try:
        row = conn.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if not row or row[0] in ("sending", "submitted", "submitted_unconfirmed",
                                "skipped_already_applied", "skipped_duplicate"):
            return False  # never let the app re-apply to something already sent
        conn.execute("DELETE FROM jobs WHERE job_id=?", (job_id,))
        conn.commit()
        return True
    finally:
        conn.close()


def build_state(since: int) -> dict:
    key, base, model = saved_key(), saved_base_url(), saved_model()
    prof_ok, prof_err = check_profile()
    res_ok, res_err = check_resume()
    with RUNNER.lock:
        total = RUNNER.dropped + len(RUNNER.lines)
        start = max(0, since - RUNNER.dropped)
        lines = RUNNER.lines[start:]
        run = {"status": RUNNER.status(), "kind": RUNNER.kind, "auto": RUNNER.auto,
               "exit_code": RUNNER.exit_code, "prompt": RUNNER.prompt}
    return {
        "run": run, "total": total, "lines": lines,
        "checks": {
            "ai": {"ok": bool(model) and (bool(key) or is_local_url(base)),
                   "base_url": base, "model": model, "key_hint": mask(key),
                   "local": is_local_url(base)},
            "profile": {"ok": prof_ok, "error": prof_err},
            "resume": {"ok": res_ok, "error": res_err},
            "login": {"ok": login_saved()},
            "browser": {"ok": BROWSER.ok()},
        },
        "frozen": FROZEN,
        "jobs": read_jobs(),
        "questions": questions_state(),
        "skips": sorted(exclude.skips()),
        "resume_choice": {"mode": own_resume.mode(), "file": own_resume.file().name if own_resume.file() else ""},
    }


def answer_book() -> AnswerBook:
    return AnswerBook(data_dir() / ANSWERS_FILE)


def transcript_path() -> Path:
    return PROJECT_DIR / "transcript.pdf"


def questions_state() -> dict:
    """What the forms asked that only the applicant can answer."""
    book, has_file = answer_book(), transcript_path().is_file()
    keep = lambda rows: [r for r in rows if r["key"] != "file:transcript"]  # noqa: E731
    pending, needed = keep(book.pending()), {}
    path = project_file("PROFILE_FILE", "profile.md")
    cv = project_file("BASE_RESUME_FILE", "base_resume.md")
    mine = about.answers(path.read_text("utf-8") if path.is_file() else "", cv.read_text("utf-8") if cv.is_file() else "")
    pending = [row for row in pending if about.yours(row["question"], row["key"])]
    for row in pending[:]:                    # "Willing to move to Torrance?" is one of the general questions
        missing = [t for t in about.topics_of(row["question"], row["key"]) if not mine[t]]
        for topic in missing:
            needed[topic] = row.get("company") or "a job form"
        if missing:
            pending.remove(row)
    if "file:transcript" in book.load() and not has_file:
        pending.append({"key": "file:transcript", "options": [], "multi": False,
                        "question": book.load()["file:transcript"]["question"]})
    return {"pending": pending, "answered": keep(book.answered()), "transcript": has_file,
            "about": [{"id": name, "question": question, "options": options, "example": example,
                       "value": mine[name], "needed": needed.get(name, "")}
                      for name, _, _, question, options, example in about.TOPICS]}


def save_about(given: dict) -> dict:
    """Your general answers, written into profile.md."""
    path = project_file("PROFILE_FILE", "profile.md")
    given = {k: str(v).strip() for k, v in given.items() if k in {t[0] for t in about.TOPICS}}
    for name, key, hint in (("graduation date", "fact:graduation", "Write graduation like May 2028."),
                            ("gpa", "fact:gpa", "Write your GPA like 3.4.")):
        if given.get(name) and not usable(key, given[name]):
            return {"ok": False, "error": hint}
    old = path.read_text("utf-8") if path.is_file() else "# Profile\n\n## Contact\n"
    new = about.write(old, given)
    if new != old:
        if path.is_file():
            path.with_suffix(path.suffix + ".bak").write_text(old, encoding="utf-8")
        path.write_text(new, encoding="utf-8")
    book, mine = answer_book(), about.answers(new)
    settled = [q["key"] for q in book.pending()
               if (t := about.topics_of(q["question"], q["key"])) and t & set(given) and all(mine[n] for n in t)]
    if settled:
        book.drop(settled)                    # asked again if a form still cannot use the answer
    return {"ok": True, "profile": new}


def save_transcript(data_b64: str) -> str:
    """Returns "" when saved, else what was wrong."""
    try:
        raw = base64.b64decode(data_b64, validate=True)
    except ValueError:
        return "Could not read that file."
    if not raw.startswith(b"%PDF"):
        return "The transcript must be a PDF."
    transcript_path().write_bytes(raw)
    os.chmod(transcript_path(), 0o600)
    return ""


def editable(name: str) -> Path | None:
    if name == "profile":
        return project_file("PROFILE_FILE", "profile.md")
    if name == "resume":
        return project_file("BASE_RESUME_FILE", "base_resume.md")
    return None


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = "ApplierGUI"
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:  # keep the terminal quiet
        pass

    # -- plumbing --------------------------------------------------------------
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in {"127.0.0.1", "localhost"}

    def _token_ok(self, query: dict) -> bool:
        supplied = self.headers.get("X-GUI-Token") or (query.get("t") or [""])[0]
        return secrets.compare_digest(supplied, TOKEN)

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: dict, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 8_000_000:
                return {}
            data = json.loads(self.rfile.read(n) or b"{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}

    # -- routes ----------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        q = parse_qs(url.query)
        if not self._host_ok():
            return self._send(403, b"Forbidden", "text/plain")
        if url.path == "/":
            if not self._token_ok(q):
                return self._send(
                    403, b"Open the address printed in the terminal (it has a secret ?t=... part).",
                    "text/plain")
            page = PAGE.replace("__TOKEN__", TOKEN).replace("__VERSION__", VERSION).encode("utf-8")
            return self._send(200, page, "text/html; charset=utf-8",
                              {"Content-Security-Policy":
                               "default-src 'self'; style-src 'unsafe-inline'; "
                               "script-src 'unsafe-inline'; frame-src 'self'; "
                               "object-src 'self'"})
        if not self._token_ok(q):
            return self._send(403, b"Forbidden", "text/plain")
        if url.path == "/api/ping":
            return self._json({"ok": True, "app": "jobright-applier", "version": VERSION})
        if url.path == "/api/state":
            LAST_SEEN[0] = time.time()
            try:
                since = int((q.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            return self._json(build_state(since))
        m = re.fullmatch(r"/api/file/(profile|resume)", url.path)
        if m:
            path = editable(m.group(1))
            text = path.read_text(encoding="utf-8") if path and path.exists() else ""
            return self._json({"name": path.name if path else "", "text": text})
        if url.path == "/my-resume":
            mine = own_resume.file()
            if mine is None:
                return self._send(404, b"Not found", "text/plain")
            pdf = mine.suffix.lower() == ".pdf"
            return self._send(200, mine.read_bytes(), "application/pdf" if pdf else "application/octet-stream",
                              {"Content-Disposition": f"{'inline' if pdf else 'attachment'}; filename*=UTF-8''{quote(mine.name)}"})
        if url.path.startswith("/resume/"):
            name = unquote(url.path[len("/resume/"):])
            root = (data_dir() / "resumes").resolve()
            f = (root / name).resolve()
            if f.parent != root or not f.is_file() or f.suffix.lower() != ".pdf":
                return self._send(404, b"Not found", "text/plain")
            return self._send(200, f.read_bytes(), "application/pdf",
                              {"Content-Disposition": f'inline; filename="{f.name}"'})
        return self._send(404, b"Not found", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        q = parse_qs(url.query)
        if not self._host_ok() or not self._token_ok(q):
            return self._send(403, b"Forbidden", "text/plain")
        data = self._body()
        try:
            if url.path == "/api/start":
                kind = data.get("kind") if data.get("kind") in ("login", "install", "browse") else "run"
                email = str(data.get("email") or "").strip()
                password = str(data.get("password") or "")
                login = (email, password) if email and password else None
                if login and "remember" in data:
                    save_login(login if data.get("remember") else None)
                RUNNER.start(kind, int(data.get("limit") or 1), bool(data.get("auto")), login)
                return self._json({"ok": True})
            if url.path == "/api/forget-login":
                save_login(None)
                return self._json({"ok": True})
            if url.path == "/api/answer":
                RUNNER.answer("y" if data.get("answer") == "yes" else
                              "n" if data.get("answer") == "no" else "")
                return self._json({"ok": True})
            if url.path == "/api/stop":
                RUNNER.stop()
                return self._json({"ok": True})
            if url.path == "/api/quit":
                self._json({"ok": True})
                threading.Thread(target=request_quit, daemon=True).start()
                return None
            if url.path == "/api/settings":
                base = str(data.get("base_url") or "").strip().rstrip("/")
                model = str(data.get("model") or "").strip()
                key = clean_key(data.get("api_key"))
                if not re.fullmatch(r"https?://[^\s]+", base):
                    return self._json({"ok": False, "error":
                        "The service address must start with http:// or https://"}, 400)
                if not model:
                    return self._json({"ok": False, "error": "Type a model name."}, 400)
                changed = base != saved_base_url()
                local = is_local_url(base)
                if not key and changed and not local:
                    return self._json({"ok": False, "error":
                        "You changed provider, so paste the API key for it."}, 400)
                set_env_value("LLM_BASE_URL", base)
                set_env_value("MODEL", model)
                if key:
                    set_env_value("LLM_API_KEY", key)
                elif local and changed:
                    set_env_value("LLM_API_KEY", "")
                return self._json({"ok": True})
            if url.path == "/api/models":
                base = str(data.get("base_url") or "").strip().rstrip("/")
                if not re.fullmatch(r"https?://[^\s]+", base):
                    return self._json({"ok": False, "error": "Fill in the service address first."}, 400)
                key = resolve_key(base, clean_key(data.get("api_key")))
                try:
                    return self._json({"ok": True, "models": fetch_models(base, key)})
                except ValueError as exc:
                    return self._json({"ok": False, "error": scrub(str(exc), key)})
            if url.path == "/api/test":
                base = str(data.get("base_url") or "").strip().rstrip("/")
                model = str(data.get("model") or "").strip()
                if not re.fullmatch(r"https?://[^\s]+", base) or not model:
                    return self._json({"ok": False, "error":
                        "Fill in the service address and a model name first."})
                key = resolve_key(base, clean_key(data.get("api_key")))
                try:
                    return self._json(run_test(base, model, key))
                except LLMError as exc:
                    return self._json({"ok": False, "error": scrub(str(exc), key)})
            if url.path == "/api/autofill":
                try:
                    raw = base64.b64decode(str(data.get("data") or ""), validate=True)
                    text = extract_text(str(data.get("name") or ""), raw)
                    client = LLMClient(saved_base_url(), saved_key(), saved_model(),
                                       timeout=240, max_retries=1, backoff_base=2.0,
                                       reasoning_effort=saved_effort())
                    old = editable("profile")
                    profile_md, resume_md = build_profile(
                        client, text, old.read_text("utf-8") if old and old.exists() else "")
                except (ValueError, OSError, LLMError) as exc:
                    return self._json({"ok": False, "error": scrub(str(exc), saved_key())})
                return self._json({"ok": True, "profile": profile_md, "resume": resume_md})
            if url.path == "/api/answers":
                answers = data.get("answers")
                answers = answers if isinstance(answers, dict) else {}
                good = {k: v for k, v in answers.items() if v is None or usable(k, str(v))}
                n = answer_book().set_answers(good)
                return self._json({"ok": n > 0 and len(good) == len(answers)})
            if url.path == "/api/about":
                given = data.get("answers")
                return self._json(save_about(given if isinstance(given, dict) else {}))
            if url.path == "/api/resume-choice":
                error = ""
                if data.get("data"):
                    error = own_resume.save(str(data.get("name") or ""), base64.b64decode(str(data["data"]), validate=True))
                if not error and data.get("mode") in ("ai", "own"):
                    if data["mode"] == "own" and own_resume.file() is None:
                        error = "Choose your resume file first."
                    else:
                        set_env_value(own_resume.SETTING, data["mode"])
                return self._json({"ok": not error, "error": error})
            if url.path == "/api/skip" and data.get("kind") in exclude.SKIPS:
                set_env_value(exclude.SKIPS[data["kind"]], "yes" if data.get("on") is True else "no")
                return self._json({"ok": True})
            if url.path == "/api/transcript":
                error = save_transcript(str(data.get("data") or ""))
                return self._json({"ok": not error, "error": error})
            if url.path == "/api/redo":
                return self._json({"ok": forget_job(str(data.get("job_id") or ""))})
            m = re.fullmatch(r"/api/file/(profile|resume)", url.path)
            if m:
                path = editable(m.group(1))
                if path is None:
                    return self._json({"ok": False, "error": "unknown file"}, 400)
                text = str(data.get("text") or "")
                if len(text) > 500_000:
                    return self._json({"ok": False, "error": "file too large"}, 400)
                if path.exists():
                    path.with_suffix(path.suffix + ".bak").write_text(
                        path.read_text(encoding="utf-8"), encoding="utf-8")
                path.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
                ok, err = (check_profile() if m.group(1) == "profile" else check_resume())
                return self._json({"ok": ok, "error": err, "saved": True})
        except RuntimeError as exc:
            return self._json({"ok": False, "error": str(exc)}, 409)
        except (ValueError, OSError) as exc:
            return self._json({"ok": False, "error": str(exc)}, 400)
        return self._send(404, b"Not found", "text/plain")


# --------------------------------------------------------------------------- #
# Page
# --------------------------------------------------------------------------- #
PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Job Applier</title>
<style>
:root{
  --bg:#f6f5f1; --card:#ffffff; --ink:#1f2328; --muted:#667085; --line:#e6e3da;
  --accent:#2f6f5e; --accent-ink:#ffffff; --accent-soft:#e3f1ec;
  --warn:#b4540a; --warn-soft:#fdf0e2; --bad:#b42318; --bad-soft:#fdeceb;
  --ok:#2f6f5e; --ok-soft:#e3f1ec; --code:#f1efe8; --shadow:0 1px 2px rgba(0,0,0,.05),0 6px 20px rgba(0,0,0,.04);
}
@media (prefers-color-scheme: dark){
  :root:not([data-theme="light"]){
    --bg:#15171a; --card:#1e2125; --ink:#eceae4; --muted:#9aa1ab; --line:#2f333a;
    --accent:#5fb89f; --accent-ink:#0f1a16; --accent-soft:#1b2d27;
    --warn:#f0a35e; --warn-soft:#2e2216; --bad:#f08a80; --bad-soft:#321b19;
    --ok:#5fb89f; --ok-soft:#1b2d27; --code:#181a1e; --shadow:none;
  }
}
*{box-sizing:border-box}
[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);
  font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
.wrap{max-width:860px;margin:0 auto;padding:28px 16px 80px}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:22px;flex-wrap:wrap}
h1{font-size:26px;margin:0;letter-spacing:-.02em}
.sub{color:var(--muted);margin:2px 0 0}
h2{font-size:15px;margin:0 0 14px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);font-weight:650}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px;margin-bottom:16px;box-shadow:var(--shadow)}
.pill{display:inline-flex;align-items:center;gap:8px;border-radius:999px;padding:6px 14px;font-weight:600;font-size:14px;background:var(--code);color:var(--muted)}
.pill i{width:9px;height:9px;border-radius:50%;background:currentColor;display:inline-block}
.pill.run{background:var(--accent-soft);color:var(--accent)} .pill.run i{animation:pulse 1.2s infinite}
.pill.wait{background:var(--warn-soft);color:var(--warn)} .pill.wait i{animation:pulse 1.2s infinite}
.pill.ok{background:var(--ok-soft);color:var(--ok)} .pill.bad{background:var(--bad-soft);color:var(--bad)}
@keyframes pulse{50%{opacity:.25}}
@media (prefers-reduced-motion:reduce){.pill i{animation:none!important}}
.check{display:flex;gap:14px;align-items:flex-start;padding:12px 0;border-top:1px solid var(--line)}
.check:first-of-type{border-top:0;padding-top:0}
.dot{flex:none;width:28px;height:28px;border-radius:50%;display:grid;place-items:center;font-weight:700;font-size:15px;margin-top:1px}
.dot.ok{background:var(--ok-soft);color:var(--ok)} .dot.no{background:var(--warn-soft);color:var(--warn)}
.check .body{flex:1;min-width:0}
.check b{display:block}
.check small{color:var(--muted);display:block;word-break:break-word}
.check .err{color:var(--bad)}
.row{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
input[type=text],input[type=email],input[type=password],input[type=number],textarea{
  font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:10px 12px;min-width:0}
input[type=text],input[type=password]{flex:1;min-width:180px}
.step input[type=email],.step input[type=password]{width:100%;margin:2px 0 8px}
input[type=number]{width:84px}
input:focus,textarea:focus,button:focus-visible,a:focus-visible,summary:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
textarea{width:100%;min-height:340px;font:14px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;resize:vertical}
button{font:inherit;font-weight:650;border-radius:12px;border:1px solid var(--line);background:var(--card);color:var(--ink);padding:10px 16px;cursor:pointer;min-height:44px}
button:hover:not(:disabled){border-color:var(--accent)}
button:disabled{opacity:.5;cursor:not-allowed}
button.primary{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
button.big{font-size:18px;padding:14px 22px;min-height:54px}
button.danger{color:var(--bad)}
button.link{border:0;background:none;color:var(--accent);padding:6px 4px;min-height:0;text-decoration:underline}
.steps{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media (max-width:620px){.steps{grid-template-columns:1fr}}
.step{border:1px solid var(--line);border-radius:14px;padding:16px;background:var(--bg)}
.step .n{display:inline-grid;place-items:center;width:26px;height:26px;border-radius:50%;background:var(--accent);color:var(--accent-ink);font-weight:700;font-size:14px;margin-right:8px}
.step p{color:var(--muted);margin:6px 0 12px;font-size:15px}
.opt{display:flex;gap:10px;align-items:flex-start;padding:8px 0}
.opt input{margin-top:5px;accent-color:var(--accent);width:18px;height:18px}
.opt small{display:block;color:var(--muted)}
.banner{border-radius:12px;padding:14px 16px;margin-bottom:14px;background:var(--accent-soft);color:var(--ink);border:1px solid var(--line)}
.banner.warn{background:var(--warn-soft)} .banner.bad{background:var(--bad-soft)}
.banner b{display:block}
pre.log{background:var(--code);border-radius:12px;padding:14px;margin:10px 0 0;max-height:340px;overflow:auto;font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-word}
details summary{cursor:pointer;font-weight:600;color:var(--muted)}
table{width:100%;border-collapse:collapse;font-size:15px}
th{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);text-align:left;padding:0 10px 8px 0}
td{padding:11px 10px 11px 0;border-top:1px solid var(--line);vertical-align:top}
td small{color:var(--muted);display:block}
.chip{display:inline-block;border-radius:999px;padding:3px 10px;font-size:13px;font-weight:650;background:var(--code);color:var(--muted);white-space:nowrap}
.chip.ok{background:var(--ok-soft);color:var(--ok)} .chip.warn{background:var(--warn-soft);color:var(--warn)} .chip.bad{background:var(--bad-soft);color:var(--bad)}
.empty{color:var(--muted);padding:6px 0}
select{font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:10px 12px;min-width:0;width:100%}
select:focus{outline:3px solid var(--accent);outline-offset:2px}
.form{display:grid;gap:4px;margin-top:14px}
.form label{font-weight:650;margin-top:10px}
.form small{color:var(--muted)}
.form input[type=text],.form input[type=password]{width:100%}
.form .row{margin-top:6px}
.aisum{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.aisum .chip{font-size:14px;padding:5px 12px}
#aiForm summary{margin-top:14px;color:var(--accent)}
#aiMsg{margin-top:10px;font-weight:600}
#aiMsg.ok{color:var(--ok)} #aiMsg.bad{color:var(--bad)}
a{color:var(--accent);font-weight:600}
#bannerCard{padding:0;border:0;box-shadow:none;background:none}
@media (max-width:620px){
  .wrap{padding-top:20px}
  table,tbody,tr,td{display:block;width:100%}
  thead{display:none}
  tr{padding:12px 0;border-top:1px solid var(--line)}
  td{border:0;padding:3px 0}
}
.tabs{display:flex;gap:6px;margin-bottom:16px;flex-wrap:wrap}
.tabs button{border-radius:999px;min-height:40px}
.tabs button[aria-selected=true]{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.5);display:grid;place-items:center;padding:16px;z-index:10}
.modal .box{background:var(--card);border-radius:18px;max-width:560px;width:100%;padding:24px;max-height:92vh;overflow:auto;border:1px solid var(--line)}
.modal h3{margin:0 0 8px;font-size:20px}
.modal .filled{background:var(--code);border-radius:10px;padding:10px 12px;font:13px/1.5 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap;max-height:200px;overflow:auto;margin:10px 0}
.hide{display:none!important}
.q{margin-top:14px} .q b{display:block;white-space:pre-wrap}
.q label{font-weight:400!important;display:flex;gap:8px;align-items:flex-start;margin-top:6px!important}
.toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);background:var(--ink);color:var(--bg);padding:10px 18px;border-radius:999px;font-weight:600;z-index:20}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Job Applier <small class="sub">__VERSION__</small></h1>
      <p class="sub">Tailors your resume and fills in applications. You press the buttons.</p>
    </div>
    <span style="display:flex;gap:10px;align-items:center">
      <span id="pill" class="pill"><i></i><span id="pillText">Ready</span></span>
      <button id="btnQuit" title="Close Job Applier">Quit</button>
    </span>
  </header>

  <div class="tabs" role="tablist">
    <button role="tab" id="tab-home" aria-selected="true">Home</button>
    <button role="tab" id="tab-info" aria-selected="false">My info</button>
  </div>

  <main id="home">
    <section class="card" id="bannerCard" hidden></section>

    <section class="card" id="qCard" hidden>
      <h2>Questions for you</h2>
      <p class="sub" id="qCount" style="margin-bottom:10px"></p>
      <div class="row"><button class="primary" id="qOpen">Open My info</button></div>
    </section>

    <section class="card" id="aiCard">
      <h2>Your AI</h2>
      <div id="aiSummary" class="aisum"></div>
      <details id="aiForm">
        <summary>Choose provider, key and model</summary>
        <div class="form">
          <label for="aiProv">Provider</label>
          <select id="aiProv"></select>
          <label for="aiKey">API key</label>
          <input type="password" id="aiKey" autocomplete="off" spellcheck="false" placeholder="Paste key here">
          <small id="aiKeyHelp"></small>
          <label for="aiModel">Model (type any name)</label>
          <div class="row" style="margin-top:0">
            <input type="text" id="aiModel" list="modelList" autocomplete="off" spellcheck="false" placeholder="e.g. gpt-4o-mini">
            <button id="aiFind" type="button">Find models</button>
          </div>
          <datalist id="modelList"></datalist>
          <label for="aiUrl">Service address (base URL)</label>
          <input type="text" id="aiUrl" autocomplete="off" spellcheck="false" placeholder="https://.../v1">
          <small>Any service that works like OpenAI's API will do.</small>
          <div class="row">
            <button id="aiTest" type="button">Test it</button>
            <button id="aiSave" type="button" class="primary">Save</button>
          </div>
          <div id="aiMsg" role="status"></div>
        </div>
      </details>
    </section>

    <section class="card">
      <h2>Get ready</h2>
      <div id="checks"></div>
    </section>

    <section class="card">
      <h2>Run it</h2>
      <div class="steps">
        <div class="step">
          <div><span class="n">1</span><b>Log in to Jobright</b></div>
          <p>One time only. It is remembered afterwards.</p>
          <label for="jrEmail">Jobright email</label>
          <input type="email" id="jrEmail" autocomplete="off">
          <label for="jrPass">Jobright password</label>
          <input type="password" id="jrPass" autocomplete="off">
          <label class="opt"><input type="checkbox" id="jrRemember" checked>
            <span><b>Remember it</b><small>Logs in by itself next time. Kept unencrypted on this computer, readable only by your user account.</small></span></label>
          <button id="btnPass" class="primary">Log in</button>
          <button id="btnForget" class="link">Forget saved password</button>
          <p class="sub">Sign in with Google or LinkedIn? Use this instead:</p>
          <button id="btnLogin">Open Jobright to log in</button>
          <p class="sub">Just want to look around?</p>
          <button id="btnBrowse">Open Jobright browser</button>
        </div>
        <div class="step">
          <div><span class="n">2</span><b>Apply</b></div>
          <p>Picks your newest Jobright jobs and fills in the form. <span id="resumeNote"></span></p>
          <div class="row" style="margin:0 0 6px;align-items:center">
            <label for="limit">How many jobs?</label>
            <input type="number" id="limit" min="1" max="25" value="1">
          </div>
          <label class="opt"><input type="radio" name="mode" value="ask">
            <span><b>Ask me before sending</b><small>It fills the form, then waits for your OK.</small></span></label>
          <label class="opt"><input type="radio" name="mode" value="auto" checked>
            <span><b>Send automatically</b><small>No questions asked. Never applies to the same company twice.</small></span></label>
          <button id="btnRun" class="primary big">Start</button>
        </div>
      </div>
      <div class="row" id="stopRow" hidden><button id="btnStop" class="danger">Stop</button></div>
    </section>

    <section class="card">
      <h2>What it's doing</h2>
      <div id="stage" class="empty">Nothing running.</div>
      <details id="logBox"><summary>Show the full log</summary><pre class="log" id="log"></pre></details>
    </section>

    <section class="card">
      <h2>Jobs so far</h2>
      <div id="jobs" class="empty">Nothing yet.</div>
    </section>
  </main>

  <main id="info" hidden>
    <section class="card">
      <h2>Which resume to send</h2>
      <label class="opt"><input type="radio" name="resumeMode" value="ai">
        <span><b>AI makes one for each job</b><small>Rewords and reorders your resume to fit the job. It never adds experience.</small></span></label>
      <label class="opt"><input type="radio" name="resumeMode" value="own">
        <span><b>Send my own file</b><small>The same file for every job, exactly as you uploaded it. The AI still answers the form's questions.</small></span></label>
      <p class="sub" id="ownFile" style="margin:10px 0 6px"></p>
      <input type="file" id="ownPick" accept=".pdf,.docx" aria-label="Resume file to send">
      <div class="row"><span id="ownMsg" class="sub"></span></div>
    </section>
    <section class="card">
      <h2>Jobs to skip</h2>
      <p class="sub" style="margin-bottom:6px">A skipped job does not count as one of your tries.</p>
      <label class="opt"><input type="checkbox" name="skip" value="not_intern">
        <span><b>Internships only</b><small>Skips every job that is not an internship or co-op. "Graduate" or "New Grad" in the title means it is not one, even if Jobright lists it as an internship.</small></span></label>
      <label class="opt"><input type="checkbox" name="skip" value="phd">
        <span><b>Skip PhD jobs</b><small>Skips a job if its title or description on Jobright asks for a PhD. "Bachelor's, Master's or PhD" is not skipped.</small></span></label>
      <label class="opt"><input type="checkbox" name="skip" value="dice">
        <span><b>Skip Dice jobs</b><small>Skips a job if Jobright shows Dice as the company, or if its Apply link goes to dice.com.</small></span></label>
      <label class="opt"><input type="checkbox" name="skip" value="tiktok">
        <span><b>Skip TikTok jobs</b><small>Skips a job if Jobright shows TikTok as the company, or if its Apply link goes to a TikTok site.</small></span></label>
      <label class="opt"><input type="checkbox" name="skip" value="account">
        <span><b>Skip jobs that need an account</b><small>If a site asks you to log in or make an account, the app goes on to the next job.</small></span></label>
    </section>
    <section class="card" id="abCard">
      <h2>Questions about you</h2>
      <p class="sub" style="margin-bottom:10px">What a resume does not say. One answer here covers every way a job form asks it. Leave blank what you want to be asked about.</p>
      <div id="abList" class="form"></div>
      <div class="row"><button class="primary" id="abSave">Save answers</button><span id="abMsg" class="sub"></span></div>
    </section>
    <section class="card" id="askCard" hidden>
      <h2>Legal and personal questions</h2>
      <p class="sub" style="margin-bottom:10px">Job forms asked these and the AI never guesses them. Answer once and later forms that ask the same reuse it.</p>
      <div id="qList" class="form"></div>
      <div class="row"><button class="primary" id="qSave">Save answers</button><span id="qMsg" class="sub"></span></div>
    </section>
    <section class="card">
      <h2>My transcript (PDF)</h2>
      <p class="sub" style="margin-bottom:10px">Some forms ask for one. It only goes into transcript slots.</p>
      <input type="file" id="trFile" accept=".pdf" aria-label="Transcript PDF">
      <div class="row"><span id="trMsg" class="sub"></span></div>
    </section>
    <section class="card">
      <h2>My saved answers</h2>
      <div id="aList"></div>
    </section>
    <section class="card">
      <h2>Fill from my resume</h2>
      <p class="sub" style="margin-bottom:10px">Pick a PDF, Word, LaTeX (.tex) or text file. Your AI fills both boxes below. Check them, add work permission and salary answers, then press Save on each. The file's text is sent to your AI provider.</p>
      <input type="file" id="cvFile" accept=".pdf,.docx,.tex,.txt,.md" aria-label="Resume file">
      <div class="row"><button class="primary" id="btnFill">Fill in my info</button><span id="msgFill" class="sub"></span></div>
    </section>
    <section class="card">
      <h2>My info (profile)</h2>
      <p class="sub" style="margin-bottom:10px">Used to fill in forms. Anything missing here makes the app stop and ask you.</p>
      <textarea id="txtProfile" spellcheck="false" aria-label="Profile"></textarea>
      <div class="row"><button class="primary" id="saveProfile">Save</button><span id="msgProfile" class="sub"></span></div>
    </section>
    <section class="card">
      <h2>My resume (the original it tailors)</h2>
      <p class="sub" style="margin-bottom:10px">The app only rewords and reorders this. It never invents experience.</p>
      <textarea id="txtResume" spellcheck="false" aria-label="Base resume"></textarea>
      <div class="row"><button class="primary" id="saveResume">Save</button><span id="msgResume" class="sub"></span></div>
    </section>
  </main>
</div>

<div class="modal hide" id="modal" role="dialog" aria-modal="true" aria-labelledby="mTitle">
  <div class="box">
    <h3 id="mTitle"></h3>
    <p id="mText" style="white-space:pre-wrap;margin:0"></p>
    <div class="filled hide" id="mFilled"></div>
    <p class="sub" id="mHint" style="margin:8px 0 0"></p>
    <div class="row" id="mButtons" style="margin-top:16px"></div>
  </div>
</div>
<div id="toast" class="toast hide" role="status"></div>

<script>
"use strict";
const TOKEN = "__TOKEN__";
const $ = (id) => document.getElementById(id);
function h(tag, attrs, ...kids){
  const e = document.createElement(tag);
  for (const [k,v] of Object.entries(attrs || {})){
    if (k === "class") e.className = v;
    else if (k === "onclick") e.addEventListener("click", v);
    else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()){ if (k == null) continue; e.append(k.nodeType ? k : document.createTextNode(String(k))); }
  return e;
}
async function api(path, body){
  const opt = { headers: {"X-GUI-Token": TOKEN} };
  if (body !== undefined){ opt.method = "POST"; opt.body = JSON.stringify(body); opt.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, opt);
  return r.json();
}
function toast(msg){ const t = $("toast"); t.textContent = msg; t.classList.remove("hide"); clearTimeout(toast.t); toast.t = setTimeout(()=>t.classList.add("hide"), 2600); }

let state = null, logTotal = 0, allLines = [], lastPromptId = null;

// ---------- questions only you can answer ----------
function qControl(q, n){
  const box = h("div", {class:"q"}, h("b", {}, q.question));
  if (q.previous) box.append(h("small", {}, "Your last answer (" + [].concat(q.previous).join(", ") + ") did not fit this form."));
  if (q.key === "file:transcript"){
    box.append(h("button", {onclick: ()=>showTab("info")}, "Open My info"));
  } else if (q.options && q.options.length){
    for (const o of q.options)
      box.append(h("label", {}, h("input", {type: q.multi ? "checkbox" : "radio", name: "q" + n, value: o}), o));
  } else {
    box.append(h("input", {type:"text", name: "q" + n, autocomplete:"off", "aria-label": q.question}));
  }
  return box;
}
let qShown = [];
function renderQuestions(qs){
  qShown = qs.pending;
  const n = qShown.length + qs.about.filter(a => a.needed).length;
  $("qCard").hidden = !n;
  $("qCount").textContent = n + (n === 1 ? " answer is" : " answers are") + " missing for a job form. Fill in on My info, then press Start again.";
  $("askCard").hidden = !qShown.length;
  $("qList").replaceChildren(...qShown.map(qControl));
}
let abTyped = false;                      // do not redraw over what is half filled in
$("abList").addEventListener("input", () => { abTyped = true; });
function renderAbout(list){
  $("abList").replaceChildren(...list.map(a => {
    const box = h("div", {class:"q"}, h("b", {}, a.question), a.needed ? h("small", {class:"err"}, "Needed for " + a.needed) : null);
    if (a.options.length){
      const known = a.options.find(o => a.value.toLowerCase().startsWith(o.toLowerCase()));
      if (a.value && !known) box.append(h("small", {}, "Now: " + a.value));
      box.append(h("div", {class:"row", style:"margin-top:0"}, a.options.map(o =>
        h("label", {}, h("input", {type:"radio", name:"ab-" + a.id, value:o, checked: o === known}), o))));
    } else box.append(h("input", {type:"text", name:"ab-" + a.id, value:a.value, placeholder:a.example, autocomplete:"off", "aria-label":a.question}));
    return box;
  }));
}
$("qOpen").onclick = () => showTab("info");
$("abSave").onclick = async () => {
  const msg = $("abMsg"), answers = {};
  msg.style.color = "var(--bad)";
  if ($("txtProfile").value !== loadedProfile){ msg.textContent = "Press Save under My info (profile) first, so those changes are not lost."; return; }
  for (const a of state.questions.about){
    const inputs = [...document.getElementsByName("ab-" + a.id)];
    const hit = a.options.length ? inputs.find(i => i.checked) : inputs[0];
    if (hit && hit.value.trim() !== a.value && !(a.options.length && a.value.toLowerCase().startsWith(hit.value.toLowerCase()))) answers[a.id] = hit.value.trim();
  }
  if (!Object.keys(answers).length){ msg.style.color = ""; msg.textContent = "Nothing changed."; return; }
  const res = await api("/api/about", {answers});
  if (!res.ok){ msg.textContent = res.error; return; }
  msg.textContent = ""; $("txtProfile").value = loadedProfile = res.profile;
  abTyped = false; toast("Saved."); refresh();
};
function renderAnswers(qs){
  const list = $("aList"); list.replaceChildren();
  $("trMsg").textContent = qs.transcript ? "A transcript is saved." : "No transcript yet.";
  if (!qs.answered.length){ list.textContent = "None yet."; return; }
  for (const q of qs.answered)
    list.append(h("div", {class:"q"}, h("b", {}, q.question), [].concat(q.answer).join(", "), " \u00b7 ",
      h("button", {class:"link", onclick: async()=>{ await api("/api/answers", {answers: {[q.key]: null}}); refresh(); }}, "Forget")));
}
$("qSave").onclick = async () => {
  const answers = {};
  qShown.forEach((q, n) => {
    if (q.key === "file:transcript") return;
    const inputs = [...document.getElementsByName("q" + n)];
    const value = q.options && q.options.length
      ? inputs.filter(i => i.checked).map(i => i.value)
      : inputs.map(i => i.value.trim()).filter(v => v);
    if (value.length) answers[q.key] = q.multi ? value : value[0];
  });
  if (!Object.keys(answers).length){ $("qMsg").textContent = "Nothing filled in yet."; return; }
  const res = await api("/api/answers", {answers});
  $("qMsg").textContent = "";
  if (res.ok) toast("Saved. Press Start and those jobs are tried again.");
  else $("qMsg").textContent = "Something did not save. Write graduation like April 2029, and GPA like 3.4.";
  refresh();
};
$("trFile").onchange = async () => {
  const file = $("trFile").files[0];
  if (!file) return;
  if (file.size > 5000000){ $("trMsg").textContent = "That file is over 5 MB."; return; }
  const data = await new Promise((done) => { const r = new FileReader(); r.onload = () => done(String(r.result).split(",")[1]); r.readAsDataURL(file); });
  const res = await api("/api/transcript", {data});
  if (res.ok) await refresh(); else $("trMsg").textContent = res.error;
};

// ---------- which resume is sent ----------
function renderResumeChoice(r){
  for (const i of document.getElementsByName("resumeMode")) i.checked = i.value === r.mode;
  $("ownFile").replaceChildren(r.file ? "Your saved file: " : "No file saved yet. Choose a PDF or Word file:");
  if (r.file) $("ownFile").append(h("a", {href: "/my-resume?t=" + TOKEN, target: "_blank"}, r.file));
  $("resumeNote").textContent = r.mode === "own" ? "Sends your own resume, " + r.file + "." : "Sends a resume the AI makes for each job.";
}
async function readFile(file){
  return new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",")[1]); r.onerror = no; r.readAsDataURL(file); });
}
async function setResumeChoice(body, said){
  const res = await api("/api/resume-choice", body), msg = $("ownMsg");
  msg.style.color = res.ok ? "" : "var(--bad)"; msg.textContent = res.ok ? "" : res.error;
  if (res.ok) toast(said);
  render.rsig = null; await refresh();
  return res.ok;
}
for (const i of document.getElementsByName("resumeMode"))
  i.onchange = () => setResumeChoice({mode: i.value}, i.value === "own" ? "Your own file will be sent." : "The AI will make a resume for each job.");
$("ownPick").onchange = async () => {
  const file = $("ownPick").files[0];
  if (!file) return;
  if (file.size > 5000000){ $("ownMsg").style.color = "var(--bad)"; $("ownMsg").textContent = "That file is over 5 MB."; return; }
  await setResumeChoice({name: file.name, data: await readFile(file), mode: "own"}, "Saved. This file will be sent.");
  $("ownPick").value = "";
};

for (const i of document.getElementsByName("skip"))
  i.onchange = async () => {
    await api("/api/skip", {kind: i.value, on: i.checked});
    toast({not_intern: "Jobs that are not internships", phd: "PhD jobs", dice: "Dice jobs", tiktok: "TikTok jobs", account: "Jobs that need an account"}[i.value] + (i.checked ? " will be skipped." : " will not be skipped."));
  };

// ---------- tabs ----------
function showTab(name){
  $("home").hidden = name !== "home"; $("info").hidden = name !== "info";
  $("tab-home").setAttribute("aria-selected", name === "home");
  $("tab-info").setAttribute("aria-selected", name === "info");
  if (name === "info") loadFiles();
}
$("tab-home").onclick = () => showTab("home");
$("tab-info").onclick = () => showTab("info");

let loadedProfile = "";
async function loadFiles(){
  const [p, r] = await Promise.all([api("/api/file/profile"), api("/api/file/resume")]);
  $("txtProfile").value = p.text; $("txtResume").value = r.text;
  loadedProfile = $("txtProfile").value;
}
$("btnFill").onclick = async () => {
  const file = $("cvFile").files[0], msg = $("msgFill");
  if (!file) { msg.textContent = "Choose a file first."; return; }
  if (file.size > 5000000) { msg.textContent = "That file is over 5 MB."; return; }
  $("btnFill").disabled = true;
  msg.style.color = ""; msg.textContent = "Reading your resume. This can take a few minutes…";
  try {
    const data = await new Promise((ok, no) => { const r = new FileReader();
      r.onload = () => ok(String(r.result).split(",")[1]); r.onerror = no; r.readAsDataURL(file); });
    if (/\.(pdf|docx)$/i.test(file.name)) await api("/api/resume-choice", {name: file.name, data});   // kept, in case you want it sent as it is
    const res = await api("/api/autofill", {name: file.name, data});
    if (res.ok) { $("txtProfile").value = res.profile; $("txtResume").value = res.resume;
      msg.textContent = "Filled in. NOT saved yet: check both boxes, then press Save on each."; }
    else { msg.style.color = "var(--bad)"; msg.textContent = res.error || "That did not work."; }
  } catch (e) { msg.style.color = "var(--bad)"; msg.textContent = "That did not work."; }
  $("btnFill").disabled = false;
};
async function saveFile(which){
  const msg = $("msg" + (which === "profile" ? "Profile" : "Resume"));
  msg.textContent = "Saving…";
  const text = $(which === "profile" ? "txtProfile" : "txtResume").value;
  const res = await api("/api/file/" + which, {text});
  if (which === "profile" && res.saved) loadedProfile = text;
  msg.textContent = res.ok ? "Saved. Looks good." : "Saved, but: " + (res.error || "something is wrong");
  msg.style.color = res.ok ? "var(--ok)" : "var(--bad)";
  refresh();
}
$("saveProfile").onclick = () => saveFile("profile");
$("saveResume").onclick = () => saveFile("resume");

// ---------- actions ----------
const mode = () => document.querySelector("input[name=mode]:checked").value;
async function start(kind, extra){
  const res = await api("/api/start", {kind, limit: parseInt($("limit").value || "1", 10), auto: mode() === "auto", ...extra});
  if (!res.ok) toast(res.error || "Could not start");
  allLines = []; logTotal = 0; $("log").textContent = "";
  refresh();
}
$("btnLogin").onclick = () => start("login");
$("btnBrowse").onclick = () => start("browse");
$("btnPass").onclick = () => {
  const email = $("jrEmail").value.trim(), password = $("jrPass").value;
  if (!email || !password) { toast("Type your email and password first."); return; }
  $("jrPass").value = "";
  start("login", {email, password, remember: $("jrRemember").checked});
};
$("btnForget").onclick = async () => { await api("/api/forget-login", {}); toast("Saved password removed"); };
$("btnRun").onclick = () => {
  start("run");
};
$("btnStop").onclick = async () => { await api("/api/stop", {}); toast("Stopping…"); };
$("btnQuit").onclick = async () => {
  if (state && state.run && (state.run.status === "running" || state.run.status === "waiting") &&
      !confirm("Something is still running. Quit anyway?")) return;
  try { await api("/api/quit", {}); } catch(e) {}
  document.body.textContent = "Job Applier is closed. You can close this tab.";
};

// ---------- AI provider / key / model ----------
const PROVIDERS = [
  {id:"nvidia", name:"NVIDIA NIM (free tier)", url:"https://integrate.api.nvidia.com/v1", help:"Free key at build.nvidia.com (starts with nvapi-).", models:["z-ai/glm-5.3-flash"]},
  {id:"openai", name:"OpenAI", url:"https://api.openai.com/v1", help:"Key from platform.openai.com/api-keys.", models:["gpt-4o-mini","gpt-4.1-mini","gpt-4.1"]},
  {id:"openrouter", name:"OpenRouter (many models, some free)", url:"https://openrouter.ai/api/v1", help:"Key from openrouter.ai/keys. Model names look like openai/gpt-4o-mini.", models:["openai/gpt-4o-mini","google/gemini-2.5-flash"]},
  {id:"groq", name:"Groq (free tier, fast)", url:"https://api.groq.com/openai/v1", help:"Key from console.groq.com/keys.", models:["llama-3.3-70b-versatile"]},
  {id:"gemini", name:"Google Gemini (free tier)", url:"https://generativelanguage.googleapis.com/v1beta/openai", help:"Key from aistudio.google.com/apikey.", models:["gemini-2.5-flash","gemini-2.5-pro"]},
  {id:"together", name:"Together AI", url:"https://api.together.xyz/v1", help:"Key from api.together.ai.", models:["meta-llama/Llama-3.3-70B-Instruct-Turbo"]},
  {id:"mistral", name:"Mistral", url:"https://api.mistral.ai/v1", help:"Key from console.mistral.ai.", models:["mistral-large-latest","mistral-small-latest"]},
  {id:"ollama", name:"Ollama (runs on this computer, no key)", url:"http://localhost:11434/v1", nokey:true, help:"No key needed. Ollama must be running with the model downloaded.", models:["llama3.1"]},
  {id:"custom", name:"Other (any compatible service)", url:"", help:"Use whatever key that service gave you.", models:[]},
];
const norm = (u) => (u || "").trim().replace(/\/+$/, "").toLowerCase();
const provById = (id) => PROVIDERS.find(p => p.id === id) || PROVIDERS[PROVIDERS.length - 1];
const provFromUrl = (u) => PROVIDERS.find(p => p.url && norm(p.url) === norm(u)) || provById("custom");
let aiInit = false;

function fillModels(list){
  const dl = $("modelList"); dl.replaceChildren();
  for (const m of list) dl.append(h("option", {value: m}));
}
function setAiMsg(text, kind){ const m = $("aiMsg"); m.textContent = text || ""; m.className = kind || ""; }
function onProviderChange(userAction){
  const p = provById($("aiProv").value);
  if (p.id !== "custom") $("aiUrl").value = p.url;
  $("aiKeyHelp").textContent = p.help;
  $("aiKey").placeholder = p.nokey ? "No key needed" : "Paste key here";
  fillModels(p.models);
  if (userAction){
    $("aiKey").value = "";
    if (p.models.length) $("aiModel").value = p.models[0]; else $("aiModel").value = "";
    setAiMsg("");
  }
}
function initAiForm(ai){
  const sel = $("aiProv");
  for (const p of PROVIDERS) sel.append(h("option", {value: p.id}, p.name));
  sel.value = provFromUrl(ai.base_url).id;
  $("aiUrl").value = ai.base_url; $("aiModel").value = ai.model;
  onProviderChange(false);
  $("aiForm").open = !ai.ok;
  sel.addEventListener("change", () => onProviderChange(true));
  $("aiSave").onclick = saveAi; $("aiTest").onclick = testAi; $("aiFind").onclick = findModels;
  aiInit = true;
}
const aiBody = () => ({base_url: $("aiUrl").value.trim(), model: $("aiModel").value.trim(), api_key: $("aiKey").value.trim()});
async function withBusy(ids, fn){
  ids.forEach(i => $(i).disabled = true);
  try { await fn(); } finally { ids.forEach(i => $(i).disabled = false); }
}
async function saveAi(){
  await withBusy(["aiSave","aiTest","aiFind"], async () => {
    const res = await api("/api/settings", aiBody());
    if (res.ok){ $("aiKey").value = ""; setAiMsg("Saved.", "ok"); toast("AI settings saved"); refresh(); }
    else setAiMsg(res.error || "Could not save.", "bad");
  });
}
async function testAi(){
  await withBusy(["aiSave","aiTest","aiFind"], async () => {
    setAiMsg("Testing… free services can take up to 90 seconds.", "");
    const res = await api("/api/test", aiBody());
    setAiMsg(res.ok ? "It works. The model answered \"" + res.reply + "\" in " + res.seconds + "s." : res.error, res.ok ? "ok" : "bad");
  });
}
async function findModels(){
  await withBusy(["aiSave","aiTest","aiFind"], async () => {
    setAiMsg("Asking the provider for its models…", "");
    const res = await api("/api/models", aiBody());
    if (res.ok){ fillModels(res.models); setAiMsg("Found " + res.models.length + " models. Click the Model box to pick one, or type any name.", "ok"); }
    else setAiMsg(res.error, "bad");
  });
}
function renderAiSummary(ai){
  const box = $("aiSummary"); box.replaceChildren();
  if (!ai.ok){
    box.append(h("span", {class:"chip warn"}, "Not set up yet"), h("span", {class:"sub"}, "Open the box below, choose a provider and paste your key."));
    return;
  }
  const p = provFromUrl(ai.base_url);
  box.append(h("span", {class:"chip ok"}, p.id === "custom" ? ai.base_url : p.name), h("b", {}, ai.model),
             h("span", {class:"sub"}, ai.key_hint ? "key " + ai.key_hint : "no key needed"));
}

// ---------- render ----------
const STATUS = {
  skipped_worked_there: ["Skipped: worked there", "warn"], blocked_form_errors: ["Not sent: form errors", "bad"],
  sending: ["Sent? Check it", "warn"], skipped_duplicate: ["Skipped: already applied", "warn"],
  skipped_already_applied: ["Skipped: already applied", "warn"], skipped_not_intern: ["Skipped: not an internship", "warn"], skipped_phd: ["Skipped: PhD job", "warn"], skipped_dice: ["Skipped: Dice job", "warn"], skipped_tiktok: ["Skipped: TikTok job", "warn"], skipped_account: ["Skipped: needs an account", "warn"],
  submitted: ["Sent", "ok"], submitted_unconfirmed: ["Sent? Check it", "warn"],
  dry_run_filled: ["Filled in", "ok"], dry_run_declined: ["You skipped it", ""],
  failed: ["Failed", "bad"], new: ["Started", ""], scraped: ["Read the job", ""], resume_ready: ["Resume ready", ""], skipped: ["Skipped", ""]
};
function statusChip(s){
  if (STATUS[s]) return h("span", {class: "chip " + STATUS[s][1]}, STATUS[s][0]);
  if (s.startsWith("blocked_")) return h("span", {class: "chip warn"}, "Needs you: " + s.slice(8).replace(/-/g, " "));
  return h("span", {class: "chip"}, s);
}
function when(ts){ try { return new Date(ts).toLocaleString([], {month:"short", day:"numeric", hour:"2-digit", minute:"2-digit"}); } catch(e){ return ""; } }

function renderChecks(c){
  const box = $("checks"); box.replaceChildren();
  const row = (ok, title, detail, extra, isErr) => h("div", {class:"check"},
    h("div", {class: "dot " + (ok ? "ok" : "no"), "aria-hidden": "true"}, ok ? "\u2713" : "!"),
    h("div", {class:"body"}, h("b", {}, title), detail ? h("small", {class: isErr ? "err" : ""}, detail) : null, extra));
  box.append(
    row(c.ai.ok, c.ai.ok ? "AI is set up" : "AI not set up",
        c.ai.ok ? null : "Use the Your AI box above.", null),
    row(c.profile.ok, c.profile.ok ? "Your info is filled in" : "Your info needs fixing",
        c.profile.ok ? null : c.profile.error, c.profile.ok ? null :
        h("div", {class:"row"}, h("button", {onclick: ()=>showTab("info")}, "Open My info")), !c.profile.ok),
    row(c.resume.ok, c.resume.ok ? "Your resume is loaded" : "Your resume needs fixing",
        c.resume.ok ? null : c.resume.error, c.resume.ok ? null :
        h("div", {class:"row"}, h("button", {onclick: ()=>showTab("info")}, "Open My info")), !c.resume.ok),
    row(c.browser.ok, c.browser.ok ? "Browser is installed" : "Browser needs a one-time download",
        c.browser.ok ? null : "The app drives its own Chromium browser. This download is about 150 MB and happens once.",
        c.browser.ok ? null : h("div", {class:"row"}, h("button", {class:"primary", onclick: ()=>start("install")}, "Download browser")), false),
    row(c.login.ok, c.login.ok ? "Jobright login saved" : "Jobright login not done yet",
        c.login.ok ? "You will not need to log in again unless it expires." : "Use step 1 below. You can also do it during the first run.", null)
  );
}

function lastMatch(re){ for (let i = allLines.length - 1; i >= 0; i--){ if (re.test(allLines[i])) return allLines[i]; } return ""; }
function stageText(run){
  const L = allLines.join("\n");
  if (run.kind === "browse") return "Jobright is open in the app's browser. Close that window to use the other buttons.";
  if (run.kind === "install") return "Downloading the browser. This takes a few minutes the first time.";
  if (run.kind === "login") return "A browser window should be open on jobright.ai. Log in there. This page tells you when it is saved.";
  if (/SUMMARY/.test(L) && run.status === "waiting") return "The form is filled in. Check the browser window, then answer the question.";
  if (/Apply URL:/.test(L)) return "Filling in the application form…";
  if (/Resume: (LLM-tailored|tailored by)/.test(L)) return "Resume is ready. Opening the application…";
  if (/Resume: tailoring/.test(L)) return "Writing your tailored resume. This takes about 2 minutes, so go get a drink.";
  if (/Found \d+ candidate/.test(L)) return "Found your jobs. Reading the newest one…";
  if (/JOBRIGHT LOGIN NEEDED/.test(L)) return "Log in to Jobright in the browser window that opened. The app carries on by itself afterwards.";
  return "Starting up…";
}

function renderBanner(run){
  const card = $("bannerCard"); card.replaceChildren();
  let el = null;
  if (run.status === "done"){
    const summary = lastMatch(/Run complete:|Login saved/);
    el = h("div", {class:"banner"}, h("b", {}, run.kind === "login" ? "Login saved" : run.kind === "browse" ? "Browser closed" : run.kind === "install" ? "Browser installed" : "Finished"), summary || "All done.");
  } else if (run.status === "failed"){
    const stopped = lastMatch(/^Stopped:|^ERROR:|^Login not completed/) || "It stopped before finishing. Open the full log for details.";
    el = h("div", {class:"banner bad"}, h("b", {}, run.exit_code === 130 ? "Stopped" : "It stopped and needs you"), stopped);
  } else if (run.status === "waiting"){
    el = h("div", {class:"banner warn"}, h("b", {}, "Waiting for you"), "Answer the question on screen.");
  }
  card.hidden = !el; if (el) card.append(el);
}

function renderJobs(jobs){
  const box = $("jobs"); box.replaceChildren();
  if (!jobs.length){ box.className = "empty"; box.textContent = "Nothing yet."; return; }
  box.className = "";
  const t = h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Job"), h("th", {}, "Result"), h("th", {}, ""))));
  const tb = h("tbody", {});
  for (const j of jobs){
    const acts = [];
    if (j.url) acts.push(h("a", {href: j.url, target: "_blank", rel: "noopener noreferrer"}, "Job page"));
    if (j.resume) acts.push(" \u00b7 ", h("a", {href: "/resume/" + encodeURIComponent(j.resume) + "?t=" + TOKEN, target: "_blank"}, "My resume (PDF)"));
    if (!/^(submitted|submitted_unconfirmed|sending|skipped_already_applied|skipped_duplicate|skipped_not_intern|skipped_phd|skipped_dice|skipped_tiktok|new|scraped|resume_ready)$/.test(j.status) && !state.run.status.match(/running|waiting/))
      acts.push(" \u00b7 ", h("button", {class:"link", onclick: async()=>{ const r = await api("/api/redo", {job_id:j.job_id}); toast(r.ok ? "Will try this one again next run" : "Can't redo that one"); refresh(); }}, "Try again"));
    tb.append(h("tr", {},
      h("td", {}, h("b", {}, j.title || "(untitled)"), h("small", {}, (j.company || "") + (j.company ? " \u00b7 " : "") + when(j.updated_at || j.timestamp))),
      h("td", {}, statusChip(j.status), j.error && j.status !== "submitted" ? h("small", {}, String(j.error).slice(0, 140)) : null),
      h("td", {}, acts)));
  }
  t.append(tb); box.append(t);
}

function renderModal(run){
  const modal = $("modal");
  const p = run.prompt;
  if (!p){ modal.classList.add("hide"); lastPromptId = null; return; }
  if (p.id === lastPromptId) return;
  lastPromptId = p.id;
  const text = p.text.replace(/\s*Type 'y' to submit, 'n' to skip this job\./, "").trim();
  const btns = $("mButtons"); btns.replaceChildren();
  $("mFilled").classList.add("hide"); $("mHint").textContent = "";
  if (p.kind === "confirm"){
    $("mTitle").textContent = "Send this application?";
    $("mText").textContent = text;
    const idx = allLines.map((l,i)=>/SUMMARY/.test(l) ? i : -1).filter(i=>i>=0).pop();
    if (idx !== undefined){ $("mFilled").textContent = allLines.slice(idx + 1).join("\n").trim(); $("mFilled").classList.remove("hide"); }
    $("mHint").textContent = "Look at the Chromium window: the Submit button has a red outline. Check the form first.";
    btns.append(h("button", {class:"primary big", onclick: ()=>answer("yes")}, "Yes, send it"),
                h("button", {class:"big", onclick: ()=>answer("no")}, "No, skip this job"));
  } else {
    $("mTitle").textContent = "Your turn in the browser";
    $("mText").textContent = text;
    $("mHint").textContent = "Do what it says in the Chromium window, then press the button below.";
    btns.append(h("button", {class:"primary big", onclick: ()=>answer("yes")}, "Done, carry on"),
                h("button", {class:"big danger", onclick: async()=>{ await api("/api/stop", {}); answer("no"); }}, "Stop the run"));
  }
  modal.classList.remove("hide");
  btns.querySelector("button").focus();
}
async function answer(a){ $("modal").classList.add("hide"); await api("/api/answer", {answer: a}); refresh(); }

function render(){
  const s = state, run = s.run, c = s.checks;
  const busy = run.status === "running" || run.status === "waiting";
  const pill = $("pill"), pt = $("pillText");
  const map = {idle:["Ready",""], running:["Working","run"], waiting:["Waiting for you","wait"], done:["Finished","ok"], failed:["Stopped","bad"]};
  pill.className = "pill " + map[run.status][1]; pt.textContent = map[run.status][0];
  if (!aiInit) initAiForm(c.ai);
  renderAiSummary(c.ai);
  const sig = JSON.stringify(c);
  if (sig !== render.sig){ render.sig = sig; renderChecks(c); }
  const ready = c.ai.ok && c.profile.ok && c.resume.ok && c.browser.ok;
  $("btnRun").disabled = busy || !ready; $("btnLogin").disabled = busy || !c.browser.ok; $("btnBrowse").disabled = busy || !c.browser.ok; $("btnPass").disabled = busy || !c.browser.ok;
  $("btnRun").title = ready ? "" : "Finish the setup above first";
  $("stopRow").hidden = !busy;
  renderBanner(run);
  $("stage").className = busy ? "" : "empty";
  $("stage").textContent = busy ? stageText(run) : (run.status === "idle" ? "Nothing running." : "Not running.");
  // Redrawn only when the questions change, so half-typed answers are not lost.
  const rsig = JSON.stringify([s.resume_choice, s.skips]);
  if (rsig !== render.rsig){
    render.rsig = rsig; renderResumeChoice(s.resume_choice);
    for (const i of document.getElementsByName("skip")) i.checked = s.skips.includes(i.value);
  }
  const asig = JSON.stringify(s.questions.about);
  if (asig !== render.asig && !abTyped){ render.asig = asig; renderAbout(s.questions.about); }
  const qsig = JSON.stringify(s.questions);
  if (qsig !== render.qsig){ render.qsig = qsig; renderQuestions(s.questions); renderAnswers(s.questions); }
  const jsig = JSON.stringify([s.jobs, busy]);
  if (jsig !== render.jsig){ render.jsig = jsig; renderJobs(s.jobs); }
  renderModal(run);
}

let busyNow = false;
async function refresh(){
  if (busyNow) return; busyNow = true;
  try {
    const s = await api("/api/state?since=" + logTotal);
    if (s.total < logTotal){ allLines = []; logTotal = 0; return refresh(); }
    state = s;
    if (s.lines.length){
      allLines.push(...s.lines); logTotal = s.total;
      const log = $("log"), stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
      log.textContent = allLines.slice(-600).join("\n");
      if (stick) log.scrollTop = log.scrollHeight;
    }
    render();
    $("pill").title = "";
  } catch (e){
    $("pillText").textContent = "Lost connection (is gui.py still running?)";
    $("pill").className = "pill bad";
  } finally { busyNow = false; }
}
refresh(); setInterval(refresh, 1000);
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------- #
def lock_path() -> Path:
    return PROJECT_DIR / "gui.lock"


def reuse_running_instance() -> str | None:
    """If this same version is already open, return its address so we can show it.
    An older copy left open is closed, so it cannot keep doing the work."""
    try:
        info = json.loads(lock_path().read_text("utf-8"))
        base = f"http://127.0.0.1:{int(info['port'])}"
        token = str(info["token"])
        r = requests.get(f"{base}/api/ping", params={"t": token}, timeout=2)
        if not (r.ok and r.json().get("app") == "jobright-applier"):
            return None
        if r.json().get("version") == VERSION:
            return f"{base}/?t={quote(token)}"
        print("Closing the older copy of Job Applier that was still open.")
        requests.post(f"{base}/api/quit", params={"t": token}, json={}, timeout=5)
        for _ in range(20):
            time.sleep(0.25)
            requests.get(f"{base}/api/ping", params={"t": token}, timeout=1)
    except (OSError, ValueError, KeyError, TypeError, requests.RequestException):
        pass                              # nothing there (any more)
    return None


def main() -> int:
    if FROZEN:
        existing = reuse_running_instance()
        if existing:
            if os.environ.get("GUI_NO_BROWSER") != "1":
                webbrowser.open(existing)
            print("Job Applier is already open. Showing it.")
            return 0
    port = int(os.environ.get("GUI_PORT", "8765"))
    server = None
    for p in range(port, port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if server is None:
        print("Could not find a free port.")
        return 1
    url = f"http://127.0.0.1:{port}/?t={quote(TOKEN)}"
    SERVER.append(server)
    if FROZEN:
        try:
            lock_path().write_text(json.dumps({"port": port, "token": TOKEN}), encoding="utf-8")
            os.chmod(lock_path(), 0o600)
        except OSError:
            pass
        threading.Thread(target=idle_watchdog, daemon=True).start()
    print("\nJob Applier is running.\n")
    print(f"  Open this in your browser:  {url}\n")
    print("  (Press Ctrl+C here to close it.)\n")
    if os.environ.get("GUI_NO_BROWSER") != "1":
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nClosing...")
    finally:
        RUNNER.stop()
        server.server_close()
        if FROZEN:
            try:
                lock_path().unlink()
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
