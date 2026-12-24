"""General questions about you that a resume does not settle ("Relocate?").

You answer them once on the My info tab. The answers are lines of profile.md, so
the form filler and the AI use them for every wording a form comes up with.
"""
from __future__ import annotations

import re

from app.answers import norm
from app.facts import PROTECTED, TO_WORK, detail_asked, education, education_slot, profile_may_answer_authorization, relocation_asked
from app.history import school
from app.profile import parse_profile

YES_NO = ["Yes", "No"]
STATUS = ["US citizen", "Green card holder (permanent resident)", "Refugee or asylee", "None of these"]
CONTACT, WORK, QA = "Contact", "Work Authorization", "Standard Q&A"
# (id = how the profile is asked for it, section of profile.md, line there, question, choices, example)
TOPICS = [
    ("phone", CONTACT, "Phone", "Phone number", [], "512-555-0100"),
    ("location", CONTACT, "Location", "Where do you live?", [], "City, ST"),
    ("street", CONTACT, "Street", "Street address", [], "123 Main Street, Apt 4"),
    ("zip", CONTACT, "ZIP code", "ZIP or postal code", [], "78701"),
    ("work_authorized", WORK, "Authorized to work in the US", "Are you authorized to work in the US?", YES_NO, ""),
    ("sponsorship", WORK, "Requires sponsorship", "Do you need visa sponsorship, now or later?", YES_NO, ""),
    ("us citizenship status", WORK, "US citizenship status", "US citizenship status", STATUS, ""),
    ("citizen of", QA, "Citizen of", "Which country are you a citizen of?", [], "Canada"),
    ("18 or older", QA, "18 or older", "Are you 18 or older?", YES_NO, ""),
    ("criminal convictions", QA, "Criminal convictions", "Any criminal convictions?", YES_NO, ""),
    ("relocation", QA, "Willing to relocate", "Relocate for a job?", YES_NO, ""),
    ("remote_preference", QA, "Willing to work on-site", "Work on-site?", YES_NO, ""),
    ("start_date", QA, "Earliest start date", "When can you start?", [], "June 1, 2027"),
    ("internship length", QA, "Internship length", "How long can you stay? (internships)", [], "4 months, May to August"),
    ("salary", QA, "Expected salary", "What pay do you expect?", [], "$40 per hour"),
    ("driver's license", QA, "Driver's license", "Do you have a driver's license?", YES_NO, ""),
    ("background check", QA, "OK with a background check and drug test", "OK with a background check and drug test?", YES_NO, ""),
    ("university", QA, "University", "Which university (or last school)?", [], "University of Waterloo"),
    ("degree", QA, "Degree", "Which degree?", [], "BASc"),
    ("field of study", QA, "Field of study", "Field of study", [], "Mechatronics Engineering"),
    ("studies started", QA, "Studies started", "When did you start there?", [], "September 2024"),
    ("graduation date", QA, "Graduation date", "When do you graduate?", [], "May 2028"),
    ("gpa", QA, "GPA", "GPA (out of 4.0)", [], "3.4"),
]

# How forms ask for some of them.
WORDS = {
    "street": r"\bstreet\b|^((home|mailing|current|permanent) )?address( line 1)?$",
    "internship length": r"how (long|many (weeks|months)) (can|could|would|will|are|do) you( \w+){0,3} (stay|available|intern|commit|work)\b|"
                         r"(length|duration) of .*\bintern",
    "driver's license": r"\bdriv\w+ (s )?licen[cs]e",
    "background check": r"background (check|screen|investigat)|\bdrug (test|screen)",
}


def topics_of(question: str, key: str = "") -> set[str]:
    """Which of these settle a question from a form. Empty = it is a question of its own."""
    if key in ("fact:graduation", "fact:gpa"):
        return {"graduation date" if key == "fact:graduation" else "gpa"}
    slot = {"school": "university", "degree": "degree", "discipline": "field of study", "start-year": "studies started",
            "start-month": "studies started"}.get(education_slot(question, ""))
    if slot:
        return {slot}
    q = norm(question)
    if relocation_asked(question):
        return {"relocation"}
    if re.search(r"\bcountr(y|ies)\b( \w+){0,8} citizen", q) and re.search(r"\b(which|what|list|any|all|every)\b", q):
        return {"citizen of"}
    # "Are you a U.S. Person?" (export rules), "Are you a US citizen or permanent resident?"
    if re.search(r"\bu s person|(\bu s|\bus|american|united states) citizen|permanent resident|green card|protected individual", q):
        return {"us citizenship status"}
    if re.search(r"\bcitizen|embargo|sanction|nationalit", q):
        return {"citizen of"}
    if re.search(r"\b18\b|\bof legal age\b", q):
        return {"18 or older"}
    if re.search(r"convict|felon|criminal|misdemean", q):
        return {"criminal convictions"}
    if profile_may_answer_authorization(question):
        if re.search(r"sponsor|\bvisa\b", q):
            return {"sponsorship", "work_authorized"} if "without" in q else {"sponsorship"}
        if re.search(r"(authori[sz]|eligib|legal)\w*( \w+){0,6} " + TO_WORK, q):
            return {"work_authorized"}
    for topic, words in WORDS.items():
        if re.search(words, q):
            return {topic}
    name = detail_asked(question)
    name = "location" if name in ("state", "country") else name
    return {name} & {t[0] for t in TOPICS}


def rests_on(question: str, lines: list[str]) -> bool:
    """For the right to work and citizenship: is one of these lines your answer to that very
    question? "Authorized to work: Yes" does not make anyone a citizen."""
    labels = [norm(t[2]) for t in TOPICS if t[1] == WORK and t[0] in topics_of(question)]
    return not labels or any(norm(line).startswith(label) for line in lines for label in labels)


def yours(question: str, key: str = "") -> bool:
    """Only you can answer it: a general fact, or something legal or personal. Questions
    about one job ("Would you work at X, and why?") are for the AI and never shown here."""
    return key.startswith(("fact:", "file:")) or bool(topics_of(question, key)) or bool(PROTECTED.search(norm(question)))


def answers(md: str, resume: str = "") -> dict[str, str]:
    """What profile.md says, and for your studies otherwise the resume."""
    profile = parse_profile(md)
    if not profile.education_md.strip():
        profile.education_md = school(resume)
    studies = education(profile)
    found = {t[0]: profile.get_value(t[0]) for t in TOPICS}
    found.update({"university": studies.get("school", ""), "degree": studies.get("degree", ""),
                  "field of study": studies.get("subject", ""), "studies started": studies.get("start", "")})
    return {k: "" if "REPLACE_ME" in v else v for k, v in found.items()}


def write(md: str, given: dict[str, str]) -> str:
    """profile.md with these answers in it; every other line stays as it is."""
    before = answers(md)
    for name, section, label, *_ in TOPICS:
        value = " ".join(str(given.get(name, before[name])).split())[:200]
        if value == before[name]:
            continue
        lines, line = md.splitlines(), f"{label}: {value}"
        old = next((i for i, text in enumerate(lines) if ":" in text and not text.startswith("#") and
                    not text.startswith("-") and parse_profile(f"## {section}\n{text}").get_value(name) and
                    parse_profile("\n".join(lines[:i] + lines[i + 1:])).get_value(name) != parse_profile(md).get_value(name)), None)
        if old is not None:
            lines[old:old + 1] = [f"{lines[old].partition(':')[0]}: {value}"] if value else []
        elif value:
            head = next((i for i, text in enumerate(lines) if norm(text) == norm(section) and text.startswith("## ")), None)
            if head is None:                         # before the free text, after the other short lines
                head = next((i for i, text in enumerate(lines) if re.match(r"## (Work History|Education|Skills)", text)), len(lines))
                lines[head:head] = [f"## {section}", line, ""]
            else:
                end = next((i for i in range(head + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
                while end > head + 1 and not lines[end - 1].strip():
                    end -= 1
                lines.insert(end, line)
        md = "\n".join(lines) + "\n"
    return md
