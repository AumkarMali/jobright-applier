"""The jobs in your resume, one by one, for forms that ask for them in separate boxes."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from app.answers import norm
from app.facts import REGIONS, parse_month_year

HEADING = re.compile(r"(work|employment|professional|job|relevant) (experience|history)|^experience$|^employment$")
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
DATES = re.compile(rf"\(?((?:{MONTH} )?(?:19|20)\d\d)\s*(?:-|\u2013|\u2014|to)\s*((?:{MONTH} )?(?:19|20)\d\d|present|now|current)\)?", re.I)
TITLE = re.compile(r"\b(engineer\w*|developer|intern\w*|assistant|manager|analyst|scientist|designer|lead|director|technician|"
                   r"consultant|specialist|coordinator|officer|architect|programmer|teacher|tutor|associate|co-?op|president|"
                   r"founder|captain|member|volunteer|researcher|nurse|clerk|cashier|supervisor|administrator)\b", re.I)


@dataclass
class Job:
    title: str = ""
    company: str = ""
    location: str = ""
    start: str = ""
    end: str = ""              # "" = you still work there
    text: str = ""

    @property
    def ongoing(self) -> bool:
        """No end date, or one that is still to come."""
        return not self.end or (parse_month_year(self.end) or (0, 0)) >= time.localtime()[:2]


def school(md: str) -> str:
    """The first school of the resume, written the way profile.md has it."""
    lines, inside = md.splitlines(), False
    for i, raw in enumerate(lines):
        if re.match(r"##? ", raw):
            inside = norm(raw).startswith("education")
            continue
        when = DATES.search(raw)
        if inside and when:
            head = re.sub(r"[*#_()]", "", raw[:when.start()] + raw[when.end():]).strip(" -\u2013\u2014|,")
            if not re.search(r"\s[-\u2013\u2014|]\s", head):
                head += " - " + re.sub(r"[*#_]", "", next((t for t in lines[i + 1:i + 3] if t.strip()), "")).strip()
            return f"### {head} ({when.group(1)} - {when.group(2)})"
    return ""


def _place(text: str) -> tuple[str, str]:
    """"Firmware Engineer, Palo Alto, CA" -> ("Firmware Engineer", "Palo Alto, CA")."""
    found = re.search(r",\s*([A-Z][\w. ]+,\s*([A-Z]{2}))$", text)
    if found and found.group(2) in REGIONS:
        return text[:found.start()].strip(), found.group(1)
    before, comma, after = text.rpartition(", ")
    return (before, after) if comma and re.fullmatch(r"[A-Z][a-z]+( [A-Z][a-z]+)?", after) and not TITLE.search(after) else (text, "")


def jobs(md: str) -> list[Job]:
    """In the order of the resume. An entry whose title and company cannot be told apart
    ends the list: a wrong employer on a form is worse than none."""
    out: list[Job] = []
    inside, lines = False, md.splitlines()
    for i, raw in enumerate(lines):
        if re.match(r"##? ", raw):
            if out:
                break                                # the profile's list or the resume's, not both
            inside = bool(HEADING.search(norm(raw)))
            continue
        line = raw.strip()
        when = DATES.search(line)
        if not inside or not when or not re.match(r"###|\*\*|[A-Z]", line):
            if out and re.match(r"[-*\u2022] ", line):
                out[-1].text += ("\n" if out[-1].text else "") + line
            continue
        plain = lambda t: re.sub(r"[*#_]", "", t).strip(" -\u2013\u2014|,")  # noqa: E731
        head, extra = plain(line[:when.start()] + line[when.end():]), ""
        parts = [plain(p) for p in re.split(r"\s+[-\u2013\u2014|]\s+", head, maxsplit=1)]
        if len(parts) == 1:                          # the other half is on the next line
            extra = plain(next((t for t in lines[i + 1:i + 3] if t.strip()), ""))
            if not extra or re.match(r"\s*[-*\u2022] |#", lines[i + 1] if i + 1 < len(lines) else ""):
                break
            parts.append(extra)
        (one, place_1), (two, place_2) = _place(parts[0]), _place(parts[1])
        if bool(TITLE.search(one)) == bool(TITLE.search(two)):
            break
        title, company = (one, two) if TITLE.search(one) else (two, one)
        end = when.group(2)
        out.append(Job(title, company, place_1 or place_2, when.group(1), "" if re.match(r"(?i)present|now|current", end) else end))
    return out


SLOTS = [(name, re.compile(pattern)) for name, pattern in (
    ("title", r"((job|position|role) )?title|position|role|job"),
    ("company", r"(company|employer|organi[sz]ation)( name)?"),
    ("location", r"((job|work|company|employer) )?location|city"),
    ("start", r"from|start( date)?|date started|(from|start) date"),
    ("end", r"to|end( date)?|date ended|(to|end) date"),
    ("current", r"(i )?(am )?(currently|still) (work|employed|working)( here| in this role| at this company)?|current (job|position|role|employer)|"
                r"this is my current (job|position|role|employer)"),
    ("text", r"((job|role|position|work) )?(description|summary)|(job )?(responsibilities|duties)|(responsibilities|duties) and .*"))]


def which_job(section: str) -> int:
    """"Work Experience 2" -> 1. -1 when the heading is not about one of your jobs."""
    part = norm(section.split(" > ")[0])
    number = re.search(r"\b(\d)\b", part)
    if re.search(r"(work|employment|professional|job) (experience|history)|^(experience|employment)( \d)?$|"
                 r"(most recent|current|last|latest) (job|role|position|employer|employment)", part) and not re.search(r"reference|supervisor", part):
        return int(number.group(1)) - 1 if number and number.group(1) != "0" else 0
    return -1


def job_answer(question: str, section: str, mine: list[Job]) -> tuple[object, bool]:
    """(answer, known). An end date of a job you still have: (None, True)."""
    n, asked = which_job(section), norm(question)
    slot = next((name for name, pattern in SLOTS if pattern.fullmatch(asked)), "")
    if not slot or not 0 <= n < len(mine):
        return None, False
    if slot == "current":
        return mine[n].ongoing, True
    return getattr(mine[n], slot) or None, bool(getattr(mine[n], slot))
