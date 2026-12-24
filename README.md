# jobright-applier

A cross-platform (Windows / macOS / Linux) Python agent that:

1. opens **Jobright** (jobright.ai) in Chromium with a **persistent profile** - you log in once, the session is reused;
2. picks the **most recent job** from your account's job feed and scrapes title, company, description and the apply link;
3. generates a **tailored resume**: first it tries Jobright's own "Optimize my Resume" tool in the UI; if that isn't workable it falls back to an **NVIDIA-hosted LLM** (OpenAI-compatible endpoint) and exports a **PDF via Playwright's `page.pdf()`** - no Word/LibreOffice/wkhtmltopdf needed;
4. opens the employer/ATS application page and **autofills every mappable field** from `profile.md`, uploads the tailored resume, and answers standard questions;
5. **stops before submitting** (dry run by default) and waits for your confirmation in the terminal; `--auto` submits without asking;
6. records every job in **SQLite** so the same job is never applied to twice, and logs/screenshots everything.

> **Honesty rules baked in:** the LLM is instructed to never invent experience, skills or dates - it may only reword and reorder your `base_resume.md`. CAPTCHAs, login walls and unmapped required fields **stop the agent and ask you**; nothing is bypassed.

---

New here? Read the [step-by-step tutorial](TUTORIAL.md).

## 1. Setup

Python **3.10+** is required. Run these commands in the project folder.

### Windows 10/11 (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
```

(If `Activate.ps1` is blocked: `Set-ExecutionPolicy -Scope Process RemoteSigned` first.)

### macOS (Terminal, bash/zsh)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

### Linux (bash)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install --with-deps chromium
```

`--with-deps` installs the system libraries Chromium needs (Ubuntu/Debian uses apt; use your distro's package manager equivalent if needed). Without it Chromium may fail to launch on a minimal server.

> On Debian/Ubuntu, if `python -m venv` fails with *"ensurepip is not available"*, run `sudo apt install python3-venv` first (that's a one-time system package, not part of the app).

### Configuration

```bash
# copy the example and fill in your values
cp .env.example .env        # Windows: copy .env.example .env
```

Edit `.env` (see [4. .env variables](#4-env-variables)). The only value you *must* fill in is `LLM_API_KEY` (any OpenAI-compatible service; NVIDIA's is free at <https://build.nvidia.com>). Easier: run `bash start.sh` (or double-click `start.bat` on Windows) to open the GUI and use its **Your AI** box to pick a provider, paste a key and type any model name.

### Your data

Fill in the two templates in the project folder:

| file | purpose |
|---|---|
| `profile.md` | name, contact, work authorization, standard Q&A, work history, education, skills - **the only source for form autofill** |
| `base_resume.md` | your real resume in markdown - **the only source for the LLM** |

Replace every `REPLACE_ME`. The app refuses to run while placeholders remain.

Blank starting copies are in `examples/` (`template_profile.md`, `template_base_resume.md`). Your filled-in `profile.md` and `base_resume.md` hold personal details, so `.gitignore` keeps them out of git. (`sample_*.md` is made-up demo data used by the tests.)

---

## Installable apps (no Python needed)

Each tagged release has three downloads: `JobApplier-windows-x64.exe`, `JobApplier-macos-arm64.dmg` and `JobApplier-linux-x86_64.AppImage`. Open one and the Job Applier page opens in your browser. The first time, press **Download browser** (about 150 MB, once).

The installed app keeps its files in a per-user folder instead of next to the program:

| system | folder with `.env`, `profile.md`, `base_resume.md` |
|---|---|
| Windows | `%APPDATA%\jobright-applier` |
| macOS | `~/Library/Application Support/jobright-applier` |
| Linux | `~/.config/jobright-applier` |

Notes:

- The apps are not code-signed. Windows SmartScreen says "Windows protected your PC" (More info, then Run anyway). macOS says the app is from an unidentified developer (right-click the app, Open). Linux needs `chmod +x JobApplier-*.AppImage` first.
- The macOS build is for Apple Silicon Macs.
- Closing the browser tab quits the app after about 3 minutes, or press **Quit** on the page.

### Building the apps yourself

PyInstaller cannot cross-compile, so build on the system you want the file for:

```bash
pip install -r requirements-build.txt
python packaging/build.py        # writes the file into release/
```

`.github/workflows/release.yml` does this on Windows, macOS and Linux runners. Push a tag (`git tag v0.1.0 && git push origin v0.1.0`) to build all three and publish a GitHub Release, or run it by hand from the Actions tab.

---

## 2. First-time login

The browser profile is persistent, so you log in **once**:

```bash
python main.py --login
```

A Chromium window opens at jobright.ai. Log in manually (email code, Google, LinkedIn - whatever you use). The agent detects the login, saves the session, and exits. Every later run reuses it. Your credentials are never seen, stored or logged by this app.

## 3. Usage

```bash
# DRY RUN (default): fills everything, stops before the final submit,
# shows a summary, waits for y/n in the terminal
python main.py

# same, but process up to 3 jobs in this run
python main.py --limit 3

# submit without asking (use with care)
python main.py --auto --limit 2

# skip Jobright's own resume tool, always use the LLM
python main.py --no-resume-tool

# what has been processed?
python main.py --history
```

Per job the agent prints a **dry run summary** (every field filled, the resume uploaded, anything skipped, the exact submit button it would click - highlighted in red in the browser). You then choose: `y` = submit, `n` = skip this job.

The agent **stops and asks you** (and marks the job `blocked_*` in the DB) when it hits:

- a **CAPTCHA** (never bypassed - solve it in the browser yourself, or apply manually),
- a **login wall** on the employer/ATS site,
- a **required field** it cannot map from `profile.md` (in dry run with a visible browser you can fill it manually and press Enter to continue),
- a **Jobright session** that is no longer logged in (run `python main.py --login` again).

Unexpected failures screenshot + log + mark the job `failed` and move on to the next job. Re-running retries failed/blocked jobs but never re-touches jobs already submitted or dry-run-completed.

---

## 4. .env variables

| variable | default | meaning |
|---|---|---|
| `LLM_API_KEY` | *(empty, required except for local models)* | key for the resume-tailoring LLM, from any provider (the old name `NVIDIA_API_KEY` still works) |
| `LLM_BASE_URL` | `https://integrate.api.nvidia.com/v1` | address of any OpenAI-compatible service (OpenAI, OpenRouter, Groq, Gemini, Ollama, ...) |
| `MODEL` | `z-ai/glm-5.3-flash` | any chat model the endpoint offers |
| `HEADLESS` | `false` | run without a window. On a Linux server **with no display** you must set `true` (headed mode on a headless VM needs `xvfb-run -a python main.py`) |
| `DATA_DIR` | platform-specific per-user dir | overrides where the browser profile, SQLite DB, logs, screenshots, resumes and debug dumps live (Windows: `%LOCALAPPDATA%\jobright-applier`, macOS: `~/Library/Application Support/jobright-applier`, Linux: `~/.local/share/jobright-applier`) |
| `PROFILE_FILE` | `profile.md` | your personal info file |
| `BASE_RESUME_FILE` | `base_resume.md` | your base resume |
| `LOGIN_TIMEOUT` | `600` | seconds to wait for you to log in manually |
| `PAGE_TIMEOUT` | `30` | per-action browser timeout (s) |
| `LLM_TIMEOUT` / `LLM_MAX_RETRIES` / `LLM_BACKOFF_BASE` | `300` / `4` / `2.0` | LLM call timeout, retry count, exponential backoff base |
| `REASONING_EFFORT` | *(automatic)* | automatic sends `low` to NVIDIA only; set a value to always send it, or leave it empty to never send it |

All file I/O is explicit UTF-8; all paths are built with `pathlib`; the app never shells out to OS-specific tools and uses no OS-specific signal handling (Ctrl+C = clean `KeyboardInterrupt` + browser closed).

---

## 5. How it works / project layout

```
main.py              CLI: --auto --limit N --login --history --no-resume-tool
app/
  config.py          .env loading (python-dotenv), platformdirs data dir, Settings
  logsetup.py        UTF-8 rotating file log + console
  human.py           HumanNeeded exception, terminal confirm/pause helpers
  profile.py         profile.md / base_resume.md parsing (utf-8)
  llm.py             any OpenAI-compatible client: retry + backoff, self-adjusting requests, strict no-invention prompt
  resume.py          markdown -> HTML -> PDF via headless Chromium page.pdf()
  db.py              SQLite job store (dedupe by Jobright job id)
  agent.py           orchestration loop (no browser internals) - scheduler-ready
  web/
    browser.py       persistent-context Chromium session, screenshots, debug dumps
    jobright.py      login state, job feed, job scraping, apply-URL resolution,
                     Jobright resume-tool attempt
    web/ats.py       general application engine, submit gate
    web/form.py      reads any form and fills in its controls
    web/lever.py     the script for Lever forms (jobs.lever.co)
tests/smoke_test.py  CI smoke test - imports, config, SQLite, LLM retry against a
                     localhost stub, PDF generation, autofill on a local fixture.
                     Never touches Jobright or any real site.
.github/workflows/smoke.yml  runs the smoke test on ubuntu/windows/macos runners
```

**Selector philosophy:** selectors were written from the live Jobright DOM (verified on the public site: `/jobs/info/<id>` URLs, `SIGN IN`/`JOIN NOW` + `logined` flag for login state, `h1` title, "Company · … ago" heading, description ending at the *H1B Sponsorship* section, `APPLY NOW` / `Optimize my Resume` buttons). Matching prefers roles, labels and visible text; hashed CSS classes are only a last-resort fallback. When a lookup fails, a debug bundle (screenshot + HTML + accessibility tree) is written to `DATA_DIR/debug/` so a selector can be fixed quickly.

**Scheduler-ready:** all browser code lives in `app/web/*`; `JobAgent.run()` is a plain method, so a cron/systemd/scheduler can call it in a loop for 24/7 VM operation (set `HEADLESS=true`).

---

## 6. Known limitations

- **Logged-in-only pages could not be inspected** without a real account: the exact layout of the logged-in feed, the apply-popup behavior and Jobright's resume-tool dialogs are written defensively (multiple fallbacks + debug dumps). Expect to refine a selector once on first real use - the debug bundle makes that a two-minute fix.
- **Workday** applications render in nested cross-origin frames and custom widgets; the engine scans all frames but very custom controls may end up in "unmapped required field" (which correctly stops and asks).
- **Cover letters** are not auto-generated. If an application requires one, the agent stops and asks (add a generic answer to Standard Q&A if you want it filled).
- Jobright's resume tool is tried first as requested, but its UI changes often; if no download affordance is detected the agent falls back to the LLM path (and says so in the log).
- Multi-step forms are handled up to 6 Continue-steps; longer chains stop and ask.
- Re-running skips jobs with terminal statuses (`submitted`, `dry_run_filled`, `dry_run_declined`, `skipped`); `failed`/`blocked_*` jobs are retried on the next run.
- Check the terms of service of the sites you apply through and apply at a reasonable rate; this tool automates *your* applications from *your* account.

## 7. Lever autofill: test results

Applications on `jobs.lever.co` use their own script, `app/web/lever.py`. Every other site uses the general one, `app/web/ats.py`.

Tested on 23 December 2026 with saved copies of eight real Lever forms, run with Lever's own page scripts. Lever's servers were simulated, so no application was sent. The applicant was made up, and the AI's answers were written by hand in advance. Each value the form would have sent was compared with the expected one.

| form | general script | Lever script |
|---|---|---|
| Toyota Research Institute | failed | passed |
| Until | passed | passed |
| Bright Machines | passed | passed |
| Palantir | passed | passed |
| Zoox | failed | passed |
| Match Group | failed | passed |
| Waabi | passed | passed |
| Veeva | passed | passed |
| **total** | **5 of 8** | **8 of 8** |

The Lever script in harder situations:

| situation | result |
|---|---|
| Lever takes 9 seconds to read the resume | 8 of 8 |
| Lever cannot read the resume | 8 of 8 |
| starting from the job advert instead of the form | 7 of 8 |

Not solved or not tested yet:

- **Wrong city, once:** in the advert run, Palantir's form was sent with the AI's guess instead of the applicant's city. The cause is not known.
- **Human check:** Lever's Submit button can show an hCaptcha puzzle. The app never bypasses it. With `--auto` it is written to wait up to 3 minutes for you to solve it, but that part has not been tested.
- **No real submission** has been made with the Lever script, and the hand-written answers say nothing about how good a real AI's answers are.
- `tests/smoke_test.py` has not been run since these changes. Some of the answers it expects are out of date.

## 8. Improving it further

In this order:

1. **Fix the wrong city.** Start at `fill_location` in `app/web/lever.py`. When picking from Lever's list fails, `by_ai` in `app/web/ats.py` asks the AI, which can guess a city. Try the pick again and never let the AI choose where the applicant lives. Then run the Palantir form from its advert many times.
2. **Test the human check:** a puzzle that is solved, one that is not, and one that appears late. Nothing may count as sent unless Lever's thank-you page appears.
3. **Update and run the tests:** `python tests/smoke_test.py` and `python tests/e2e_test.py`.
4. **Add the Lever test bench to `tests/`.** The one used above is not in this repository. Use a made-up applicant, never a real profile.
5. **Try one real Lever job** without `--auto`, and read every answer before you confirm.

To add a script for another job site (Greenhouse, Ashby, Workday, ...):

1. Save a few real application pages from different companies, and list the question types they use.
2. Run the general script on them first and write down what fails. Only fix what really fails.
3. Create `app/web/<site>.py` with a class that builds on `_Application`, as `Lever` does. Replace only what the site does differently: `read` (find the questions), `fill` (put an answer in), `upload` (the resume) and `asks_again` (after Submit).
4. Add the site to `site_script` in `app/web/ats.py`.
5. Compare every value the form would send with what you expect. "It finished" is not proof that the answers are right.

Keep to these rules:

- Let the AI answer the questions. A site script should only know how the site's form works, not the answers to single questions.
- Questions on **My info** stay general. Questions about one job are for the AI.
- Never bypass a CAPTCHA, and never test by sending applications to real employers.
- Never commit `.env`, `profile.md`, `base_resume.md`, a transcript or a login file.

## 9. Troubleshooting

| symptom | fix |
|---|---|
| `playwright._impl._errors.Error: Executable doesn't exist` | run `playwright install chromium` (Linux: `playwright install --with-deps chromium`) |
| Browser opens but "not logged in" every time | don't delete `DATA_DIR/browser-profile`; run `python main.py --login` |
| Linux server, headed mode hangs | no display: use `HEADLESS=true` or `xvfb-run -a python main.py` |
| Selector breakage after a site redesign | check `DATA_DIR/debug/*.{png,html,a11y.json}`, update the selector in `app/web/jobright.py` or `app/web/ats.py` |
| `LLMError: HTTP 429` after retries | rate limit - the backoff grows (`2,4,8,16s`); wait or reduce `--limit` |
