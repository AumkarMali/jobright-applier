"""Parse profile.md and base_resume.md (UTF-8 markdown templates).

profile.md layout (parsed here):

    # Profile
    ## Contact
    Name: ...
    Email: ...
    ## Work Authorization
    Authorized to work in the US: Yes
    ## Standard Q&A
    Years of experience: 7
    ## Work History   (free markdown, used by the LLM)
    ## Education      (free markdown)
    ## Skills         (free markdown)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

PLACEHOLDER_MARKERS = ("REPLACE_ME", "REPLACE ME", "<fill", "[fill me]")


def read_text(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(
            f"Required file not found: {path}. "
            "Fill in the template in the project folder first."
        )
    return path.read_text(encoding="utf-8")


def _split_sections(md: str) -> dict[str, str]:
    """Map '## Section name' -> section body (keeps ### subsections)."""
    sections: dict[str, str] = {}
    current = "_top"
    buffer: list[str] = []
    for line in md.splitlines():
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            sections[current] = "\n".join(buffer).strip()
            current = match.group(1).lower()
            buffer = []
        else:
            buffer.append(line)
    sections[current] = "\n".join(buffer).strip()
    return sections


def _parse_kv(block: str) -> dict[str, str]:
    """Parse 'Key: value' lines into a case-insensitive dict."""
    result: dict[str, str] = {}
    for line in block.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key and value:
            result[key] = value
    return result


@dataclass
class ProfileData:
    contact: dict[str, str] = field(default_factory=dict)
    authorization: dict[str, str] = field(default_factory=dict)
    qa: dict[str, str] = field(default_factory=dict)
    work_history_md: str = ""
    education_md: str = ""
    skills_md: str = ""
    raw_md: str = ""

    # ------------------------------------------------------------------ #
    def _lookup(self, *aliases: str) -> str:
        """Case-insensitive key lookup with substring aliases."""
        for source in (self.contact, self.authorization, self.qa):
            for key, value in source.items():
                for alias in aliases:
                    if alias == key:
                        return value
        for source in (self.contact, self.authorization, self.qa):
            for key, value in source.items():
                for alias in aliases:
                    if alias in key:
                        return value
        return ""

    # Convenience getters used by the autofill engine. ------------------- #
    def get_value(self, canonical: str) -> str:
        table: dict[str, tuple[str, ...]] = {
            "first_name": ("first name", "given name"),
            "last_name": ("last name", "surname", "family name"),
            "full_name": ("name", "full name"),
            "email": ("email", "e-mail"),
            "phone": ("phone", "mobile", "cell", "telephone"),
            "location": ("location", "city", "address", "where located"),
            "linkedin": ("linkedin",),
            "github": ("github",),
            "website": ("website", "portfolio", "personal site", "blog", "url"),
            "years_experience": ("years of experience", "years experience",
                                 "total years of experience"),
            "salary": ("salary", "compensation", "pay expectation",
                       "expected pay"),
            "work_authorized": ("authorized to work", "work authorization",
                                "legally authorized"),
            "sponsorship": ("sponsorship", "sponsor", "visa"),
            "relocation": ("relocat",),
            "start_date": ("start date", "availability", "notice period",
                           "earliest start"),
            "remote_preference": ("remote", "onsite", "on-site", "hybrid",
                                  "work style"),
            "why_company": ("why", "motivation", "interest"),
        }
        aliases = table.get(canonical, (canonical,))
        value = self._lookup(*aliases)
        if value:
            return value
        # Derive first/last name from the full name (never invented - just
        # splitting what the user wrote).
        if canonical in {"first_name", "last_name"}:
            full = self._lookup("name", "full name")
            tokens = full.split() if full else []
            if tokens:
                return tokens[0] if canonical == "first_name" else " ".join(tokens[1:])
        return ""

    def all_scalar_values(self) -> dict[str, str]:
        merged: dict[str, str] = {}
        merged.update(self.authorization)
        merged.update(self.qa)
        merged.update(self.contact)
        return merged


def parse_profile(md: str) -> ProfileData:
    sections = _split_sections(md)
    profile = ProfileData(raw_md=md)
    for name, body in sections.items():
        if name.startswith("contact"):
            profile.contact = _parse_kv(body)
        elif name.startswith("work auth"):
            profile.authorization = _parse_kv(body)
        elif name.startswith("standard q") or name.startswith("q&a") or name.startswith("qa"):
            profile.qa = _parse_kv(body)
        elif name.startswith("work history") or name.startswith("experience"):
            profile.work_history_md = body
        elif name.startswith("education"):
            profile.education_md = body
        elif name.startswith("skills"):
            profile.skills_md = body
    return profile


def load_profile(path: Path) -> ProfileData:
    profile = parse_profile(read_text(path))
    missing = [key for key in ("email", "full_name") if not profile.get_value(key)]
    if missing:
        raise ValueError(
            f"profile.md at {path} is missing required contact fields: "
            f"{', '.join(missing)}"
        )
    if any(marker.lower() in profile.raw_md.lower() for marker in PLACEHOLDER_MARKERS):
        raise ValueError(
            f"profile.md at {path} still contains REPLACE_ME placeholders - "
            "fill it in before running."
        )
    return profile


def load_base_resume(path: Path) -> str:
    text = read_text(path)
    if "REPLACE_ME" in text or "REPLACE ME" in text:
        raise ValueError(
            f"base_resume.md at {path} still contains REPLACE_ME placeholders - "
            "fill it in before running."
        )
    if len(text.strip()) < 200:
        raise ValueError(f"base_resume.md at {path} looks too short to be a real resume.")
    return text
