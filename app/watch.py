"""A record of every application, to see afterwards what happened the way you saw it:
what each page asked, what was filled in and why, every question to the AI with its
reply, how long it took, and pictures. One folder per application in "watch" in the
data folder; the newest 60 are kept. Nothing of it leaves this computer.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
from pathlib import Path

KEEP = 60


class _Record(logging.Handler):
    """Also takes in the normal log lines, so that everything is in one place."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.folder: Path | None = None
        self.began, self.pictures, self.shown = 0.0, 0, ""

    def emit(self, record: logging.LogRecord) -> None:
        self.note("log", text=record.getMessage()[:600])

    def start(self, root: Path, name: str, **about) -> None:
        self.end()
        try:
            folder = Path(root) / f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^A-Za-z0-9]+', '-', name)[:40]}"
            folder.mkdir(parents=True, exist_ok=True)
            old = sorted(p for p in folder.parent.iterdir() if re.match(r"\d{8}-\d{6}-", p.name))
            for gone in old[:-KEEP]:
                shutil.rmtree(gone, ignore_errors=True)
        except OSError:
            return
        self.folder, self.began, self.pictures, self.shown = folder, time.monotonic(), 0, ""
        logging.getLogger().addHandler(self)
        self.note("start", name=name, **about)

    def end(self, **result) -> None:
        if self.folder is not None:
            self.note("end", **result)
            logging.getLogger().removeHandler(self)
            self.folder = None

    def note(self, what: str, **more) -> None:
        if self.folder is None:
            return
        line = json.dumps({"t": round(time.monotonic() - self.began, 1), "what": what, **more}, ensure_ascii=False, default=str)
        try:
            with (self.folder / "log.jsonl").open("a", encoding="utf-8") as out:
                out.write(line + "\n")
        except OSError:
            pass

    def form(self, form) -> None:
        """What the page asks and shows now, if anything about it is new."""
        if self.folder is None:
            return
        asks = [{k: v for k, v in {
            "question": i.question, "section": i.box["section"], "kind": i.kind, "required": i.required, "shows": i.box["current"],
            "options": (i.options or [])[:40], "hint": i.box["hint"][:160], "red": i.box["red"]}.items() if v} for i in form.items + form.files]
        buttons = [b["text"] + (" (grey)" if b["off"] else "") for b in form.buttons if not b["junk"]][:25]
        shown = json.dumps([form.url, asks, buttons], ensure_ascii=False)
        if shown != self.shown:
            self.shown = shown
            self.note("page", url=form.url, asks=asks, buttons=buttons, alerts=form.alerts)

    def picture(self, page, name: str) -> None:
        if self.folder is None:
            return
        self.pictures += 1
        file = f"{self.pictures:02d}-{re.sub(r'[^A-Za-z0-9]+', '-', name)[:40]}.jpg"
        try:
            page.screenshot(path=str(self.folder / file), type="jpeg", quality=55, full_page=True, scale="css",
                            timeout=8000, caret="initial")
            self.note("picture", file=file)
        except Exception as exc:  # noqa: BLE001 - a picture is never worth a failed application
            self.note("picture", failed=str(exc).splitlines()[0][:200])


_record = _Record()
start, end, note, form, picture = _record.start, _record.end, _record.note, _record.form, _record.picture
