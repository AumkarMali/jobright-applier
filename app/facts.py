"""Answers that follow directly from what you wrote, worked out without the AI.

Also says which questions the AI must never answer: anything about who you are
legally or personally. Those come from your profile or from you, or stay empty.
"""
from __future__ import annotations

import re

from app.answers import AnswerBook, norm

SENSITIVE = re.compile(
    r"citizen|residen|embargo|sanction|export|\bitar\b|clearance|crim|felony|misdemean|"
    r"convict|background check|drug|gender|\brace\b|ethnic|hispanic|latin[ox]|veteran|"
    r"disab|orientation|transgender|pronoun|religio|authori[sz]|sponsor|\bvisa\b|"
    r"\b18\b|\bage\b|certify|attest|previously|former|relative|related to|non ?compete|"
    r"government|\bgpa\b|grade point|graduat|how did you (hear|learn|find)|"
    r"only interested|interested in (a )?(summer|winter|fall|spring)|other terms|"
    r"prefer|confirm(?! (your |the )?(e ?mail|phone|mobile|number|password))|acknowledge|\bagree|"
    r"russia|belarus|\bcuba\b|\biran\b|north korea|syria|crimea|most interested|interests? you most|"
    r"cover letter|signature|\bsign\b")

# Only your own words settle these: a wrong answer is a false statement, or reaches a stranger.
# Everything else (terms to agree to, "did you work here before?", ...) the AI may choose.
TO_WORK = r"(work(ing)?|employ(ed|ment)?)\b"          # "eligible for our Employee Referral Bonus" is about something else
PROTECTED = re.compile(
    r"citizen|nationalit|\bu s person|green card|\bresiden(t|cy)|embargo|sanction|\bexport (control|licen|regulat|complian|administrat)|\bitar\b|"
    r"\bcrim(e|inal)|felon|misdemean|convict|gender|\brace\b|ethnic|hispanic|latin[ox]|veteran|disab|orientation|transgender|pronoun|religio|"
    r"authori[sz](ed|ation)|eligib\w*( \w+){0,6} " + TO_WORK + r"|(work|employment) eligib|sponsor|\bvisa\b|right to work|"
    r"\blegal(ly)? (age|status|right|able|allowed|entitled|permitted)|\b18\b(?! (month|week|hour))|\bage\b|birth|\bgpa\b|grade point|graduat|"
    r"social security|\bssn\b|passport|\breferences?\b|emergency|(current|present|previous|last|recent) (\w+ )?(salary|compensation|pay|wage)|score|"
    r"russia|belarus|\bcuba\b|\biran\b|north korea|syria|crimea|\bstreet\b|\baddress\b|\be ?mail\b|\b(tele)?phone\b|^mobile$|\bzip\b|postal")

DEMOGRAPHIC = re.compile(
    r"gender|\brace\b|ethnic|hispanic|latin[ox]|veteran|disab|orientation|transgender|pronoun")
DECLINE = re.compile(
    r"decline|prefer not|do n t wish|don t wish|not wish|choose not|not to (answer|say|disclose|self)|"
    r"do not (wish|want) to")
US_NAMED = re.compile(r"\bunited states\b|\bu s\b|\busa?\b(?! (to|with|at)\b)")
OTHER_COUNTRY = re.compile(
    r"\bcanada\b|united kingdom|\buk\b|\beurope|\beu\b|germany|france|ireland|india|"
    r"australia|new zealand|japan|singapore|china|israel|netherlands|mexico|brazil|"
    r"country (in which|where|you)|(country|location) (of|for) (this |the )?(job|role|position)")

FACT_QUESTIONS = {
    "graduation": "When do you expect to graduate? (month and year, for example April 2029)",
    "gpa": "What is your GPA out of 4.0?",
}

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]
TERMS = {"winter": 0, "spring": 1, "summer": 2, "fall": 3, "autumn": 3}
REGIONS = dict(pair.split(":") for pair in (
    "AL:Alabama|AK:Alaska|AZ:Arizona|AR:Arkansas|CA:California|CO:Colorado|CT:Connecticut|DE:Delaware|"
    "FL:Florida|GA:Georgia|HI:Hawaii|ID:Idaho|IL:Illinois|IN:Indiana|IA:Iowa|KS:Kansas|KY:Kentucky|"
    "LA:Louisiana|ME:Maine|MD:Maryland|MA:Massachusetts|MI:Michigan|MN:Minnesota|MS:Mississippi|"
    "MO:Missouri|MT:Montana|NE:Nebraska|NV:Nevada|NH:New Hampshire|NJ:New Jersey|NM:New Mexico|"
    "NY:New York|NC:North Carolina|ND:North Dakota|OH:Ohio|OK:Oklahoma|OR:Oregon|PA:Pennsylvania|"
    "RI:Rhode Island|SC:South Carolina|SD:South Dakota|TN:Tennessee|TX:Texas|UT:Utah|VT:Vermont|"
    "VA:Virginia|WA:Washington|WV:West Virginia|WI:Wisconsin|WY:Wyoming|DC:District of Columbia|"
    "AB:Alberta|BC:British Columbia|MB:Manitoba|NB:New Brunswick|NL:Newfoundland and Labrador|"
    "NS:Nova Scotia|NT:Northwest Territories|NU:Nunavut|ON:Ontario|PE:Prince Edward Island|QC:Quebec|"
    "SK:Saskatchewan|YT:Yukon").split("|"))
CANADA = set("AB BC MB NB NL NS NT NU ON PE QC SK YT".split())


def sensitive(question: str) -> bool:
    return bool(SENSITIVE.search(norm(question)))


# What a question asks for: (the words that say so, other words it may contain).
# Any word beyond these ("manager's", "current", "Kubernetes") makes it a different
# question, and then the AI or you decide.
DETAILS = {
    "first_name": (r"(first|given) names?|forename", "legal preferred official"),
    "last_name": (r"(last|family) names?|surname", "legal official"),
    "full_name": (r"names?", "full legal complete official preferred"),
    "email": (r"e ?mail", "address personal primary preferred contact best confirm confirmation verify "
                          "repeat again re enter reach get touch"),
    "phone": (r"(tele|cell ?|mobile )?phone|mobile|cell|(primary|contact) number", "number personal primary preferred home contact "
                          "best mobile cell confirm verify again re enter reach get touch call"),
    "linkedin": (r"linked ?in", "profile url link page address"),
    "github": (r"git ?hub", "profile url link page address account"),
    "website": (r"web ?site|portfolio|blog|home ?page", "personal url link address portfolio blog website"),
    "zip": (r"(zip|postal|post) ?code|zip", "zip postal"),
    "state": (r"state|province", "province territory region current home"),
    "country": (r"country", "region current home residence"),
    "location": (r"location|city|where (are you|do you) (currently )?(based|live|living|located)",
                 "city town state province country current home"),
    "years_experience": (r"years?(?=.* experience\b)|experience(?=.* years\b)", "experience years total overall "
                         "professional relevant work working industry full time paid"),
    "salary": (r"salary|compensation|pay\b|wage|remuneration|(hourly|daily|day|weekly|monthly|pay) rate",
               "expected expectation expectations desired target requirement requirements range base rate usd "
               "dollars annual annually yearly year hourly hour daily day weekly week monthly month gross amount s"),
    "relocation": (r"relocat\w*", "willing open able consider if required needed"),
    "start_date": (r"start( date)?|available|availability", "date earliest soon soonest first available possible "
                   "desired preferred work working new job begin"),
    "why_company": (r"why|what interests you|what attracts you|what excites you",
                    "want interested interest join apply applying work working here company role position team "
                    "opportunity job about like did choose"),
}
NEUTRAL = set("a an and any are as at be can could do does enter for give have how i if in is it many me much my "
              "of on or our per please provide s share so tell than that the this to us we what when where which "
              "will with would you your".split())
PEOPLE = re.compile(
    r"\breferences?\b|referee|referr(al|ed|er)|emergency|next of kin|guardian|spouse|"
    r"(manager|supervisor)( s)? (contact|details|information)|(your|previous|current) (manager|supervisor)")
# Under these headings the questions are about someone else, or about the past.
ELSEWHERE = re.compile(
    PEOPLE.pattern + r"|(recent|previous|past|last|current|former) (job|role|position|employer|employment|company)|"
    r"(work|employment|professional|job) (experience|history)|employment|^experience|education|school|university")
SOMEONE_ELSE = re.compile(
    PEOPLE.pattern + r"|parent|manager|supervisor|recruiter|colleague|co ?worker|friend|relative|"
    r"\b(company|employer|school|university)\b")
# The same for a heading on a form, where "Employment Application" is only its title.
PAST_SECTION = re.compile(
    PEOPLE.pattern + r"|(recent|previous|past|last|current|former) (job|role|position|employer|employment|company)|"
    r"(work|employment|professional|job) (experience|history)|"
    r"^(\w+ ){0,2}((?<!for )employment(?! (application|form|opportunit|inquiry))|education|school|university|experience)( \w+)?$")
DEPENDS_ON_SECTION = {"first_name", "last_name", "full_name", "email", "phone", "zip", "state", "country",
                      "location", "salary", "start_date"}


def elsewhere(section: str) -> bool:
    """Is this heading of a form about a past job, a school or somebody else?"""
    return any(PAST_SECTION.search(norm(part)) for part in re.sub(r"\(.*?\)", " ", section).split(" > "))


def detail_asked(question: str, section: str = "", company: str = "") -> str:
    """Which of your details this asks for, or "" unless every word is accounted for."""
    q = norm(question)
    for name, (pattern, also) in DETAILS.items():
        found = re.search(rf"\b(?:{pattern})\b", q)
        if not found:
            continue
        if name == "relocation" and not relocation_asked(question):
            continue                                 # "When could you relocate?" is not a yes or no
        rest = set((q[:found.start()] + " " + q[found.end():]).split())
        if name == "why_company":                # "... to work at Initech?"
            named = re.findall(r"\b(?:at|for|join|joining|with) ((?:[A-Z][\w&.-]*\s?)+)", question)
            rest -= set(norm(" ".join([company, *named])).split())
        if rest <= NEUTRAL | set(also.split()):
            # A bare "Start date" may be a past job's; the AI can tell from the rest.
            unsure = q == "start date" or name in DEPENDS_ON_SECTION and elsewhere(section)
            return "" if unsure else name
    return ""


def about_someone_else(question: str, section: str) -> bool:
    return bool(SOMEONE_ELSE.search(norm(question)) or PEOPLE.search(norm(section)))


def place(profile) -> dict[str, str]:
    """"Austin, TX 78701" -> its city, state, country and zip."""
    parts = [p.strip() for p in profile.get_value("location").split(",") if p.strip()]
    out = {"city": parts[0]} if len(parts) > 1 else {}
    by_name = {v.lower(): k for k, v in REGIONS.items()}
    for part in parts[1:]:
        words, _, code = part.rpartition(" ") if re.search(r"\d", part) else (part, "", "")
        key = words.upper() if words.upper() in REGIONS else by_name.get(words.lower(), "")
        if key:
            out.update(state=REGIONS[key], short=key, country="Canada" if key in CANADA else "United States")
            if code:
                out["zip"] = code
        elif not re.search(r"\d", part):
            out["country"] = part
    if "country" not in out and profile.get_value("phone").startswith("+1"):
        out["country"] = "United States"
    return out


def place_in(text: str) -> str:
    """The first "City, ST" in your resume: the best guess when your info has no location."""
    for city, state in re.findall(r"\b((?:[A-Z][a-z.]+ ){0,2}[A-Z][a-z]+), ([A-Z]{2})\b", text):
        if state in REGIONS and not re.search(r"(Engineering|Science|Sciences|Arts|Studies|Business|Mathematics|Physics)$", city):
            return f"{city}, {state}"
    return ""


def detail(name: str, question: str, profile) -> list[str]:
    """Your detail, with other ways to write the same thing after it."""
    here, value = place(profile), profile.get_value(name) if name else ""
    if name == "location" and re.fullmatch(r"((what|is|your|current|home) )*(city|town)", norm(question)):
        return [here["city"], f"{here['city']}, {here.get('state', '')}"] if "city" in here else []
    if name == "location" and "state" in here:
        return [value, f"{here['city']}, {here['state']}"]
    if name == "state" and "state" in here:
        return [here["state"], here["short"]]
    if name == "country" and here.get("country") in ("United States", "USA", "US"):
        return ["United States", "United States of America", "USA", "US"]
    value = here.get(name) or value
    return [value] if value else []


PERIODS = {"hour": (r"hour|\bhr\b", ["Hourly", "Per hour", "Hour"]), "day": (r"\bday\b|daily", ["Daily", "Per day", "Day"]),
           "week": ("week", ["Weekly", "Per week", "Week"]), "month": ("month", ["Monthly", "Per month", "Month"]),
           "year": (r"annual|year|annum", ["Yearly", "Annually", "Annual", "Per year", "Year"])}


def period(text: str) -> str:
    return next((name for name, (words, _) in PERIODS.items() if re.search(words, text or "", re.I)), "")


def pay_part(question: str, pay: str, country: str) -> list[str]:
    """One box of several: the amount, the currency or the period of "$120,000 per year"."""
    q, amount = norm(question), re.search(r"\d[\d,]*(\.\d+)?\s*k?\b", pay, re.I)
    if re.fullmatch(r"(amount|value|figure|from|minimum|min)", q) and amount:
        return [amount.group()]
    if q == "currency":
        code = re.search(r"\b(USD|CAD|EUR|GBP|AUD|NZD|INR|CHF|SGD)\b", pay.upper())
        return [code.group()] if code else ["USD", "US dollar", "$"] if "$" in pay and country == "United States" else []
    if re.fullmatch(r"(pay )?(period|frequency|interval|unit|basis|per|rate type|type)", q):
        return PERIODS[period(pay)][1] if period(pay) else []
    return []


def yes_no(text: str) -> str:
    found = re.match(r"\s*(yes|no|y|n|true|false)\b", text or "", re.I)
    return "" if not found else "Yes" if found.group(1)[0].lower() in "yt" else "No"


def relocation_asked(question: str) -> bool:
    """Any wording of "would you move for this job?", also "do you live near X, or would you relocate?"."""
    q = norm(question)
    return bool(re.search(r"\brelocat\w*|\b(willing|able|open|prepared) to (move|commute or move)\b", q)) and not re.search(
        r"assist|reimburs|package|expense|stipend|bonus|without|\bnot\b|unable|unwilling|why|where|when|which|cost|how|"
        r"\b(have|are) you (ever |already |currently |previously )?relocat", q)


def relocation(question: str, profile) -> str:
    """Yes to all of them if you would move. If not, the ones that also ask whether you
    live nearby stay open."""
    would = yes_no(profile.get_value("relocation")) if relocation_asked(question) else ""
    return "" if would == "No" and re.search(r"\bor\b|resid|live|living|local|near|commut|based|located", norm(question)) else would


def work_permission(question: str, profile) -> str:
    """"Yes" / "No" to a work-permission question, from your own two statements.
    The same facts give opposite answers to "do you need sponsorship" and "can you
    work without it", so the wording is read, never guessed."""
    q = norm(question)
    sponsor = re.search(r"sponsor|\bvisa\b", q)
    allowed = re.search(r"(authori[sz]|eligib|right|permit|legal)\w*( \w+){0,6} " + TO_WORK + r"|"
                        r"(work|employment)( \w+)? (authori|eligib|permit)", q)
    if not (sponsor or allowed) or not profile_may_answer_authorization(question):
        return ""
    can = yes_no(profile.get_value("work_authorized"))
    needs = yes_no(profile.get_value("sponsorship"))
    if not sponsor:
        return "" if re.search(r"\b(what|which|status|type|kind|basis)\b", q) else can
    if re.search(r"without|\bnot? (now )?(\w+ ){0,3}(need|require|sponsor)", q):
        if needs == "Yes" or can == "No":
            return "No"
        return "Yes" if needs == "No" and can == "Yes" else ""
    asks_need = re.search(r"(require|need|request|seek)\w*( \w+){0,6} (sponsor|visa)|(sponsor\w*|visa)( \w+){0,4} "
                          r"(required|needed)|(have|need) to sponsor|sponsor (you|a visa|your)", q)
    return needs if asks_need or "sponsor" in q and not allowed else ""


def profile_may_answer_authorization(question: str) -> bool:
    """The profile speaks about the US. A question about somewhere else (or
    "the country you are applying in") is one for the person."""
    q = norm(question)
    if re.search(r"\bunited states\b|\bu s\b", q):
        return not re.search(r"\bcanada\b|united kingdom|\beu\b|europe", q)
    return not OTHER_COUNTRY.search(q)


# ---------------------------------------------------------------------- #
# Small parsers


def parse_month_year(text: str) -> tuple[int, int] | None:
    """"April 2029", "Apr. 2029", "04/2029" or "2029-04" -> (2029, 4)."""
    text = (text or "").lower()
    named = re.search(r"\b([a-z]{3,9})\.?\s*,?\s*(20\d\d)\b", text)
    if named:
        for i, month in enumerate(MONTHS, 1):
            if month.startswith(named.group(1)[:3]):
                return int(named.group(2)), i
    term = re.search(r"\b(winter|spring|summer|fall|autumn)\s*(20\d\d)\b", text)
    if term:
        return int(term.group(2)), {"winter": 2, "spring": 5, "summer": 8}.get(term.group(1), 12)
    for pattern, order in ((r"\b(\d{1,2})\s*/\s*(20\d\d)\b", (2, 1)),
                           (r"\b(20\d\d)\s*-\s*(\d{1,2})\b", (1, 2))):
        found = re.search(pattern, text)
        if found:
            year, month = int(found.group(order[0])), int(found.group(order[1]))
            if 1 <= month <= 12:
                return year, month
    return None


def parse_date(text: str) -> tuple[int, int, int] | None:
    """"June 1, 2027", "1 June 2027", "06/01/2027", "2027-06-01" or "June 2027"."""
    low = (text or "").lower()
    for pattern, order in ((r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", (1, 2, 3)), (r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", (3, 1, 2)),
                           (r"\b([a-z]{3,9})\.? (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})\b", (3, 1, 2)),
                           (r"\b(\d{1,2})(?:st|nd|rd|th)? ([a-z]{3,9})\.?,? (\d{4})\b", (3, 2, 1))):
        found = re.search(pattern, low)
        if found:
            year, month, day = (found.group(i) for i in order)
            number = int(month) if month.isdigit() else next(
                (i for i, name in enumerate(MONTHS, 1) if name.startswith(month[:3])), 0)
            if 1 <= number <= 12 and 1 <= int(day) <= 31:
                return int(year), number, int(day)
    month_year = parse_month_year(text)
    return (*month_year, 1) if month_year else None


def term_option(options: list[str], year: int, month: int) -> str:
    """Pick "Spring 2028" / "Summer 2028 or later" / "Earlier than Fall 2026"."""
    mine = year * 10 + (1 if month <= 5 else 2 if month <= 8 else 3)
    for option in options:
        text = norm(option)
        found = re.search(r"(winter|spring|summer|fall|autumn) (20\d\d)", text)
        if not found:
            continue
        theirs = int(found.group(2)) * 10 + TERMS[found.group(1)]
        if re.search(r"earlier than|before|prior to", text):
            hit = mine < theirs
        elif re.search(r"or later|or after|and beyond|onwards?|later than", text):
            hit = mine >= theirs
        elif re.search(r"or earlier|or before", text):
            hit = mine <= theirs
        else:
            hit = mine == theirs
        if hit:
            return option
    return ""


def gpa_option(options: list[str], gpa: float) -> str:
    """Pick the range a GPA falls in ("3.6 or above", "3.1 - 3.3", ...)."""
    gpa = int(gpa * 10 + 1e-6) / 10          # 3.46 must not become 3.5
    for option in options:
        text = option.lower()
        text = re.sub(r"\(.*?\)|out of\s*\d(\.\d+)?", "", text)
        numbers = [float(n) for n in re.findall(r"\d\.\d+|\b\d\b", text)]
        if not numbers:
            continue
        if re.search(r"below|lower|under|less", text):
            low, high = 0.0, numbers[0]
        elif re.search(r"above|higher|over|more|\+", text):
            low, high = numbers[0], 9.0
        elif len(numbers) >= 2:
            low, high = numbers[0], numbers[1]
        else:
            low = high = numbers[0]
        if low <= gpa <= high:
            return option
    return ""


def usable(key: str, value: str) -> bool:
    """Whether a typed answer to one of the fact questions can be understood."""
    if key == "fact:graduation":
        return parse_month_year(value) is not None
    if key == "fact:gpa":
        found = re.fullmatch(r"\s*(\d(\.\d+)?)\s*(/\s*4(\.0+)?)?\s*", value)
        return bool(found) and float(found.group(1)) <= 4.3
    return True


def fact(name: str, profile, book: AnswerBook | None) -> str:
    """A fact you answered in the app, or one written in the profile."""
    keys = {"graduation": ("graduation date", "expected graduation", "graduation"),
            "gpa": ("gpa", "grade point average")}[name]
    saved = (book.load().get(f"fact:{name}") or {}).get("answer") if book else None
    if saved:
        return str(saved)
    for source in (profile.contact, profile.authorization, profile.qa):
        for key, value in source.items():
            if key in keys:
                return value
    return ""


def education(profile) -> dict[str, str]:
    """Your school: what you typed on My info, else the resume's latest entry."""
    out = _written_education(profile)
    for key, name in (("school", "university"), ("degree", "degree"), ("subject", "field of study"), ("start", "studies started")):
        typed = profile.qa.get(name, "")
        if typed:
            out[key] = typed
            if key == "degree":
                out["level"] = _level(typed)
    return out


def _level(degree: str) -> str:
    abbrev = re.sub(r"[^a-z]", "", degree.lower())
    if re.match(r"(bas|bsc|bs$|ba$|beng|bmath|bcs|bba|bachelor)", abbrev):
        return "Bachelor"
    if re.match(r"(mas|msc|ms$|ma$|meng|mmath|mba|master)", abbrev):
        return "Master"
    return "Doctor" if re.match(r"(phd|doctor)", abbrev) else degree


def _written_education(profile) -> dict[str, str]:
    """The latest entry: "### School - BASc, Subject (Sept. 2024 - Present)"."""
    for line in profile.education_md.splitlines():
        line = line.strip().strip("#*- ").strip()
        if not line:
            continue
        found = re.match(r"(?P<school>.+?)\s+[-\u2013\u2014|]\s+(?P<degree>[^,(]+)"
                         r"(,\s*(?P<subject>[^(]+?))?\s*(\((?P<dates>[^)]*)\))?\s*$", line)
        if not found:
            return {}
        out = {k: (v or "").strip() for k, v in found.groupdict().items()}
        parts = re.split(r"\s[-\u2013\u2014]\s|\sto\s", out.pop("dates"))
        out["start"] = parts[0].strip() if parts and parts[0] else ""
        out["end"] = parts[1].strip() if len(parts) > 1 else ""
        out["level"] = _level(out["degree"])
        return out
    return {}


# ---------------------------------------------------------------------- #


def education_slot(label: str, field_id: str) -> str:
    """"school" / "degree" / "discipline" / "start-month" / ... or ""."""
    found = re.match(r"(school|degree|discipline|start-month|start-year|end-month|end-year)--\d",
                     field_id or "")
    if found:
        return found.group(1)
    text = norm(label)
    if text in ("school", "university", "degree", "discipline", "field of study", "major"):
        return {"university": "school", "field of study": "discipline",
                "major": "discipline"}.get(text, text)
    found = re.fullmatch(r"(start|end) date (month|year)", text)
    return f"{found.group(1)}-{found.group(2)}" if found else ""


def derive(question: str, options: list[str] | None, field_id: str, profile,
           book: AnswerBook | None, company: str) -> tuple[str | None, str]:
    """(answer, missing fact). ("", "") style: (None, "") means "no idea"."""
    q = norm(question)
    options = options or []

    slot = education_slot(question, field_id)
    if slot:
        edu = education(profile)
        if slot == "school":
            return edu.get("school") or None, ""
        if slot == "degree":
            return edu.get("level") or None, ""
        if slot == "discipline":
            return edu.get("subject") or None, ""
        which, unit = slot.split("-")
        if which == "start":
            when = parse_month_year(edu.get("start", ""))
        else:
            when = parse_month_year(fact("graduation", profile, book) or edu.get("end", ""))
            if not when:
                return None, "graduation"
        if not when:
            return None, ""
        return (str(when[0]) if unit == "year" else MONTHS[when[1] - 1].title()), ""

    allowed = work_permission(question, profile)
    if allowed:
        return allowed, ""

    about = DEMOGRAPHIC.search(q)
    if about:
        stated = next((v for k, v in profile.qa.items() if about.group() in norm(k)), "")
        if stated:                           # you wrote it down yourself
            return stated, ""
        for option in options:
            if DECLINE.search(norm(option)):
                return option, ""
        return None, ""

    if re.search(r"\bgpa\b|grade point", q):
        found = re.search(r"\d(\.\d+)?", fact("gpa", profile, book))
        if not found:
            return None, "gpa"
        if options:
            return gpa_option(options, float(found.group())) or None, ""
        return found.group(), ""

    if re.search(r"graduat", q) and re.search(r"date|when|expected|year|term", q):
        when = parse_month_year(fact("graduation", profile, book) or education(profile).get("end", ""))
        if not when:
            return None, "graduation"
        if options:
            return term_option(options, *when) or None, ""
        return f"{MONTHS[when[1] - 1].title()} {when[0]}", ""

    name = norm(company).split()[:1]
    if re.search(r"(previously|ever|currently|former).{0,60}(work|employ|intern|contract)", q) \
            and name and re.search(rf"\b{re.escape(name[0])}\b", q) \
            and not re.search(r"relative|family|friend|spouse|household|anyone|someone|do you know", q):
        # Jobs at past employers never get this far, so the answer is no.
        return "No", ""

    return None, ""
