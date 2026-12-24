#!/usr/bin/env python3
"""jobright-applier CLI.

    python main.py [--auto] [--limit N] [--login] [--no-resume-tool]

- Dry run is the default: everything is filled in, but the final submit waits
  for your confirmation in the terminal. --auto submits without asking.
- Ctrl+C (KeyboardInterrupt) closes the browser cleanly; no OS-specific
  signal handling is used anywhere.
"""
from __future__ import annotations

import argparse
import sys

from app.agent import JobAgent
from app.config import Settings
from app.db import JobStore
from app.human import HumanNeeded
from app.llm import LLMClient, LLMError
from app.logsetup import setup_logging
from app.profile import load_base_resume, load_profile
from app.web.browser import BrowserSession
from app.web.jobright import JobrightDriver


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="jobright-applier",
        description="Tailor a resume with Jobright or any OpenAI-compatible LLM and apply to "
                    "your most recent Jobright job, with autofill + dry run.",
    )
    parser.add_argument("--auto", action="store_true",
                        help="submit applications without confirmation "
                             "(default: dry run)")
    parser.add_argument("--limit", type=int, default=1, metavar="N",
                        help="max jobs to process this run (default 1)")
    parser.add_argument("--login", action="store_true",
                        help="open Jobright, wait for you to log in once, "
                             "then exit (saves the session)")
    parser.add_argument("--browse", action="store_true",
                        help="just open Jobright in the app's browser until you close it")
    parser.add_argument("--no-resume-tool", action="store_true",
                        help="skip Jobright's own resume tool and always use "
                             "the LLM fallback")
    parser.add_argument("--history", action="store_true",
                        help="print the processed-jobs table and exit")
    return parser.parse_args(argv)


def browse(settings: Settings) -> int:
    """Open Jobright with the saved login and wait until the window is closed."""
    with BrowserSession(settings) as session:
        try:
            JobrightDriver(session, settings).open_home()
            print("Jobright is open. Close the browser window when you are done.")
            while session.context.pages:
                session.context.pages[0].wait_for_timeout(1000)
        except KeyboardInterrupt:
            pass
        except Exception as exc:  # noqa: BLE001 - closing the window lands here too
            if session.context.pages:
                print(f"ERROR: {type(exc).__name__}: {exc}")
                return 1
    return 0


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    settings = Settings.load()
    settings.ensure_dirs()
    log_file = setup_logging(settings.log_dir)

    print(f"jobright-applier | data dir: {settings.data_dir} | log: {log_file}")

    if args.history:
        store = JobStore(settings.db_file)
        rows = store.recent(50)
        if not rows:
            print("No jobs processed yet.")
        for row in rows:
            print(f"  {row['timestamp']}  {row['status']:<22} "
                  f"{(row['title'] or '?')[:38]} @ {(row['company'] or '?')[:24]}  "
                  f"{row['url']}")
        return 0

    if args.browse:
        return browse(settings)

    try:
        profile = load_profile(settings.profile_file)
        base_resume = load_base_resume(settings.base_resume_file)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}")
        return 2

    # Fail fast on a missing key before touching the browser (when the LLM
    # will actually be needed).
    if not args.login:
        try:
            LLMClient(settings.llm_base_url, settings.llm_api_key,
                      settings.model)
        except LLMError as exc:
            print(f"ERROR: {exc}")
            return 2

    if args.login:
        with BrowserSession(settings) as session:
            driver = JobrightDriver(session, settings)
            try:
                driver.ensure_logged_in()
            except HumanNeeded as exc:
                print(f"Login not completed: {exc.detail}")
                return 1
        print("Login saved in the browser profile. Future runs reuse it.")
        return 0

    store = JobStore(settings.db_file)
    try:
        agent = JobAgent(
            settings=settings,
            profile=profile,
            base_resume_md=base_resume,
            store=store,
            auto=args.auto,
            limit=max(1, args.limit),
            try_jobright_resume_tool=not args.no_resume_tool,
        )
        summary = agent.run()
    except HumanNeeded as exc:
        print(f"\nStopped: {exc.reason} - {exc.detail}")
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted by user (Ctrl+C) - closing browser cleanly.")
        return 130
    finally:
        store.close()

    print(f"\nRun complete: {summary['processed']} processed, "
          f"{summary['skipped_known']} skipped or already done. DB: {settings.db_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
