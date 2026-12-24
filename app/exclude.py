"""Skip jobs at places the person has already worked, and the kinds they ticked
under "Jobs to skip" on My info.

Employers are read from the headings of the Experience / Work History sections,
plus anything listed under "## Skip Companies" in profile.md.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from dotenv import dotenv_values

from app.paths import app_home, resource_dir

SUFFIX = re.compile(r"\b(inc|llc|ltd|limited|corp|corporation|company|co|gmbh|plc|motors inc)\b\.?", re.I)


# the ticks, kept in .env: "yes" or "no"
SKIPS = {"not_intern": "INTERNSHIPS_ONLY", "phd": "SKIP_PHD", "dice": "SKIP_DICE",
         "tiktok": "SKIP_TIKTOK", "account": "SKIP_ACCOUNT"}
PHD = r"\bph\.? ?d'?s?\b|\bdoctora(?:l|te)\b"
LOWER = r"\bbachelor|\bmaster|\bundergrad|\b[bm]\.?(?:a\.?)?s\.?c?\b|\b[bm]\.?eng\b"
# "BS, MS or PhD": one of several degrees
ONE_OF = re.compile(rf"(?:{LOWER}).{{0,40}}(?:\bor\b|/|,).{{0,10}}(?:{PHD})|(?:{PHD}).{{0,40}}(?:\bor\b|/|,).{{0,10}}(?:{LOWER})", re.I)


def skips() -> set[str]:
    """What is ticked. Read from .env each time, so a change counts for the next run."""
    try:
        saved = dotenv_values(app_home() / ".env")
    except OSError:
        return set()
    return {kind for kind, key in SKIPS.items() if (saved.get(key) or "").strip().lower() == "yes"}


def is_internship(title: str, label: str = "") -> bool:
    """The title decides, then Jobright's label. "Graduate" and "New Grad" jobs are full
    time, also the ones Jobright lists as internships."""
    if re.search(r"(?<!under[ -])\bgrad(uate)?s?\b", title, re.I):
        return False
    return bool(re.search(r"\bintern(ship)?s?\b|\bco-?ops?\b", f"{title} {label}", re.I))


def on_dice(company: str, apply_url: str = "") -> bool:
    """Posted by Dice (Jobright shows it as the company), or the link leads there."""
    host = urlparse(apply_url).hostname or ""
    return company.strip().lower() in ("dice", "dice.com") or host == "dice.com" or host.endswith(".dice.com")


def on_tiktok(company: str, apply_url: str = "") -> bool:
    """TikTok is the company, or the link leads to one of its sites (lifeattiktok.com)."""
    return "tiktok" in company.lower().replace(" ", "") or "tiktok" in (urlparse(apply_url).hostname or "")


def phd_only(title: str, description: str, assistant) -> bool:
    """Is this job closed to anyone without a PhD, or on the way to one? When only the
    description mentions it, the AI reads whether that is a must."""
    lower = re.compile(LOWER, re.I)
    if re.search(PHD, title, re.I):
        return not lower.search(title)
    if not re.search(PHD, description, re.I) or ONE_OF.search(description):
        return False
    print("   The description mentions a PhD: asking the AI if it is a must ...")
    must = assistant.needs_phd(title, description) if assistant is not None else None
    return not lower.search(description) if must is None else must


DIVISIONS = {"motors", "networks", "energy", "labs", "technologies", "technology", "systems",
             "group", "canada", "usa"}


def _norm(text: str) -> str:
    return " " + " ".join(re.sub(r"[^a-z0-9]+", " ", SUFFIX.sub(" ", text.lower())).split()) + " "


def past_employers(*markdown: str) -> list[str]:
    """Heading lines from work sections, and explicit skip entries (normalised)."""
    found: list[str] = []
    for md in markdown:
        section = ""
        for line in md.splitlines():
            line = line.strip()
            if line.startswith("## "):
                section = line[3:].lower()
            elif "skip" in section and line.lstrip("-* "):
                found.extend(_norm(x) for x in line.lstrip("-* ").split(",") if x.strip())
            elif ("experience" in section or "work history" in section or "employment" in section) \
                    and (line.startswith("###") or line.startswith("**")):
                found.append(_norm(line.strip("#* ")))
    return [f for f in found if f.strip()]


def bundled_history() -> list[str]:
    """The resume built into a personal build. Settings copied by an older
    version are never overwritten, so its employers count as well."""
    found = []
    for name in ("profile.md", "base_resume.md"):
        try:
            found.append((resource_dir() / "personal" / name).read_text(encoding="utf-8"))
        except OSError:
            pass
    return found


def _organisations(*markdown: str) -> set[str]:
    """The separate parts of work headings, e.g. {" tesla ", " nokia ", ...}."""
    found: set[str] = set()
    for md in markdown:
        for line in md.splitlines():
            if line.strip().startswith(("###", "**")):
                parts = [x.strip() for x in re.split(r"\s[-\u2013\u2014|@]\s|[,()]", line.strip("#* "))]
                # "Palo Alto, CA" is a place, not somewhere they worked.
                found.update(_norm(x) for x, after in zip(parts, parts[1:] + [""])
                             if not re.fullmatch(r"[A-Z]{2}", after) and not re.fullmatch(r"[A-Z]{2}", x))
    return found


def worked_there(company: str, employers: list[str]) -> bool:
    name = _norm(company)
    if len(name.strip()) <= 2:
        return False
    # "Tesla Motors" or "Nokia Networks" is still Tesla or Nokia.
    short = " " + " ".join(w for w in name.split() if w not in DIVISIONS) + " "
    return any(name in e or len(short.strip()) > 2 and e == short for e in employers)


def past_employer_of(company: str, apply_url: str, *markdown: str) -> str:
    """Why this job must be skipped, or "". Checks the company name and, in case
    Jobright names it oddly, the web address applications go to."""
    texts = [*markdown, *bundled_history()]
    employers = past_employers(*texts)
    known = _organisations(*texts) | set(employers)
    name = _norm(company)
    short = " " + " ".join(w for w in name.split() if w not in DIVISIONS) + " "
    if worked_there(company, employers) or (short != name and short in known):
        return company
    labels = (urlparse(apply_url).hostname or "").split(".")
    site = labels[-2] if len(labels) > 1 else ""
    return site if len(site) > 3 and f" {site} " in known else ""
