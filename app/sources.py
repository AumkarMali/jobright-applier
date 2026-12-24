"""Find a job on the employer's own job board when Jobright's link fails.

Uses the public posting feeds that Greenhouse, Lever and Ashby offer to anyone.
Companies on other systems (Workday and so on) are not covered.
"""
from __future__ import annotations

import difflib
import logging
import re

import requests

log = logging.getLogger(__name__)

BOARDS = (
    ("https://boards-api.greenhouse.io/v1/boards/{}/jobs", "jobs", "title", ("absolute_url",)),
    ("https://api.lever.co/v0/postings/{}?mode=json", None, "text", ("applyUrl", "hostedUrl")),
    ("https://api.ashbyhq.com/posting-api/job-board/{}", "jobs", "title", ("applyUrl", "jobUrl")),
)


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def board_names(company: str) -> list[str]:
    # Only the whole name: a shorter guess could be a different company.
    words = re.findall(r"[a-z0-9]+", re.sub(r"\b(inc|llc|ltd|corp|co)\b\.?", "", company.lower()))
    return list(dict.fromkeys(["".join(words), "-".join(words)])) if words else []


def find_posting(company: str, title: str, get=requests.get) -> str:
    """The application address for this exact role, or ""."""
    wanted = _words(title)
    for name in board_names(company):
        for address, listing, title_key, url_keys in BOARDS:
            try:
                reply = get(address.format(name), timeout=10)
                if reply.status_code != 200:
                    continue
                data = reply.json()
                jobs = data.get(listing, []) if listing else data
                # The same title word for word: "Summer 2027" is not "Summer 2026",
                # and several matches mean we cannot know which one was meant.
                hits = [j for j in jobs if difflib.SequenceMatcher(
                    None, _words(str(j.get(title_key, ""))), wanted).ratio() == 1.0]
            except (requests.RequestException, ValueError, AttributeError) as exc:
                log.debug("job board %s: %s", name, exc)
                continue
            if len(hits) == 1:
                for key in url_keys:
                    if str(hits[0].get(key, "")).startswith("https://"):
                        return hits[0][key]
    return ""
