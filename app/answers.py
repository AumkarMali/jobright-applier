"""Questions only the applicant can answer.

When a form asks something the profile does not settle (GPA, citizenship, which
office you want...), it is written to answers.json. You answer it once in the
app and every later form that asks the same thing uses that answer.

The questions are text from employers' websites: stored and shown as plain
text, never run or obeyed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

FILE_NAME = "answers.json"
MAX_OPTIONS = 40          # longer lists (schools, countries) get a text box


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


def key_for(question: str, options: list[str] | None = None) -> str:
    """Same question with the same choices = same key."""
    key = norm(question)
    if options and len(options) <= MAX_OPTIONS:
        digest = hashlib.sha1("|".join(sorted(norm(o) for o in options)).encode()).hexdigest()
        key += "#" + digest[:8]
    return key


class AnswerBook:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def lookup(self, question: str, options: list[str] | None = None):
        """Your saved answer (text, or a list for tick-box questions), or None."""
        data, asked = self.load(), norm(question)
        entry = data.get(key_for(question, options)) or {}
        if entry.get("answer"):
            return entry["answer"]
        # Asked before with other choices: your answer counts if it is one of these too.
        for key, entry in data.items():
            answer = entry.get("answer")
            if answer and key.split("#")[0] == asked and (
                    not options or all(a in options for a in (answer if isinstance(answer, list) else [answer]))):
                return answer
        return None

    def ask(self, key: str, question: str, options: list[str] | None = None,
            multi: bool = False, company: str = "") -> None:
        """Note a question for you to answer. Being asked again means the answer
        on file did not fit, so it is set aside and you are asked afresh."""
        data = self.load()
        entry = data.get(key) or {"answer": None, "asked": time.time()}
        if entry.get("answer"):
            entry.update(previous=entry["answer"], answer=None)
        entry.update(question=question[:600], multi=multi, company=company[:80],
                     options=list(options or [])[:MAX_OPTIONS]
                     if options and len(options) <= MAX_OPTIONS else [])
        data[key] = entry
        self._save(data)

    def set_answers(self, answers: dict) -> int:
        """{key: text | [text] | None}. None or empty forgets the answer."""
        data = self.load()
        changed = 0
        for key, value in answers.items():
            entry = data.get(key)
            if entry is None:
                continue
            if isinstance(value, list):
                value = [str(v)[:300] for v in value if str(v).strip()]
                if entry.get("options"):
                    value = [v for v in value if v in entry["options"]]
            elif value is not None:
                value = str(value).strip()[:600]
                if entry.get("options") and value and value not in entry["options"]:
                    continue
            entry["answer"] = value or None
            changed += 1
        self._save(data)
        return changed

    def drop(self, keys) -> None:
        if keys:
            self._save({k: v for k, v in self.load().items() if k not in keys})

    def pending(self) -> list[dict]:
        return self._listed(answered=False)

    def answered(self) -> list[dict]:
        return self._listed(answered=True)

    def _listed(self, answered: bool) -> list[dict]:
        rows = [{"key": k, **v} for k, v in self.load().items()
                if bool(v.get("answer")) == answered]
        return sorted(rows, key=lambda r: r.get("asked", 0))
