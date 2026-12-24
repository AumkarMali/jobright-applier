"""Never apply anywhere twice.

One application per company. Counted: everything this app ever sent (or may
have sent), and any list you bring from elsewhere in the "applied" folder, such
as "Job Applications.csv" from LinkedIn's "Get a copy of your data".
"""
from __future__ import annotations

import csv
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# Send was pressed: it went, or it may have.
SENT_STATUSES = ("sending", "submitted", "submitted_unconfirmed", "skipped_already_applied")
EXTRA = re.compile(r"\b(inc|llc|ltd|limited|corp|corporation|company|co|gmbh|plc|the|"
                   r"technologies|technology|labs|group|holdings)\b\.?", re.I)


def company_key(name: str) -> str:
    return "".join(re.findall(r"[a-z0-9]+", EXTRA.sub(" ", (name or "").lower())))


def url_key(url: str) -> str:
    """The posting itself, without tracking tags."""
    parts = urlparse(url or "")
    ids = sorted((k, v) for k, v in parse_qs(parts.query).items()
                 if k.lower() in ("gh_jid", "jid", "jobid", "job_id", "id", "token"))
    return f"{parts.netloc.lower()}{parts.path.rstrip('/')}{ids or ''}" if parts.netloc else ""


def listed_elsewhere(folder: Path) -> set[str]:
    found: set[str] = set()
    for path in sorted(folder.glob("*")) if folder.is_dir() else []:
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        if path.suffix.lower() == ".csv":
            for row in csv.DictReader(text.splitlines()):
                found.update(company_key(v) for k, v in row.items()
                             if k and "company" in k.lower() and isinstance(v, str))
        elif path.suffix.lower() == ".txt":
            found.update(company_key(line) for line in text.splitlines())
    return found - {""}


def applied_before(store, folder: Path, company: str, apply_url: str = "") -> str:
    """Why this must not be applied to, or "" when it is new."""
    name, address = company_key(company), url_key(apply_url)
    for row in store.sent():
        if name and company_key(row["company"]) == name:
            return f"already applied to {row['company']} ({row['title']})"
        if address and url_key(row.get("apply_url") or "") == address:
            return "this exact posting was already applied to"
    if name and name in listed_elsewhere(folder):
        return f"{company} is on your list of places already applied to"
    return ""
