"""Tailored-resume rendering: markdown -> HTML -> PDF.

The PDF is produced with Playwright's page.pdf() in a disposable headless
Chromium, so there are no OS-specific dependencies (no Word, LibreOffice,
wkhtmltopdf...). page.pdf() is Chromium-only and works in headless mode on
Windows, macOS and Linux alike.
"""
from __future__ import annotations

import html as html_module
import re
import threading
from pathlib import Path

RESUME_CSS = """
@page { margin: 0; }
* { box-sizing: border-box; }
body {
  font-family: "Segoe UI", "Helvetica Neue", Arial, "Noto Sans", sans-serif;
  font-size: 10.5pt;
  line-height: 1.45;
  color: #1a1a1a;
  margin: 0;
  padding: 14mm 15mm;
}
h1 { font-size: 19pt; margin: 0 0 2pt 0; letter-spacing: 0.3pt; }
h2 {
  font-size: 11.5pt; text-transform: uppercase; letter-spacing: 1pt;
  border-bottom: 1px solid #999; padding-bottom: 2pt;
  margin: 12pt 0 5pt 0; color: #222;
}
h3 { font-size: 10.5pt; margin: 8pt 0 2pt 0; }
p { margin: 2pt 0; }
ul { margin: 2pt 0 6pt 0; padding-left: 16pt; }
li { margin: 1.5pt 0; }
a { color: #1a1a1a; text-decoration: none; }
.contact { margin-bottom: 4pt; color: #333; }
"""


def _inline(text: str) -> str:
    """Bold, italic and links inside an already-escaped string."""
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        r'<a href="\2">\1</a>',
        text,
    )
    return text


def markdown_to_html(md: str) -> str:
    """Small, dependency-free markdown subset renderer (headings, lists,
    bold/italic, links, paragraphs). Input is HTML-escaped first."""
    out: list[str] = []
    in_list = False
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            out.append(f"<p>{_inline(' '.join(paragraph))}</p>")
            paragraph.clear()

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for raw_line in md.splitlines():
        line = raw_line.rstrip()
        escaped = html_module.escape(line, quote=False)

        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        bullet = re.match(r"^\s*[-*]\s+(.*)$", line)

        if heading:
            flush_paragraph()
            close_list()
            level = min(len(heading.group(1)), 4)
            out.append(f"<h{level}>{_inline(html_module.escape(heading.group(2), quote=False))}</h{level}>")
        elif bullet:
            flush_paragraph()
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(html_module.escape(bullet.group(1), quote=False))}</li>")
        elif not line.strip():
            flush_paragraph()
            close_list()
        else:
            close_list()
            paragraph.append(escaped.strip())

    flush_paragraph()
    close_list()
    return "\n".join(out)


def resume_html(markdown_text: str) -> str:
    body = markdown_to_html(markdown_text)
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        f"<style>{RESUME_CSS}</style></head><body>{body}</body></html>"
    )


def _render_pdf_now(html_doc: str, out_pdf: Path) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html_doc, wait_until="load")
            page.pdf(
                path=str(out_pdf),
                format="A4",
                print_background=True,
                margin={"top": "0mm", "bottom": "0mm", "left": "0mm", "right": "0mm"},
            )
        finally:
            browser.close()


def render_resume_pdf(markdown_text: str, out_pdf: Path) -> Path:
    """Render markdown resume to PDF via headless Chromium's page.pdf().

    Runs in its own thread: the applier already has a Playwright session open
    on the main thread, and Playwright's sync API refuses to start a second
    one in a thread that is already running its event loop.
    """
    out_pdf = Path(out_pdf).resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)

    html_doc = resume_html(markdown_text)
    errors: list[BaseException] = []

    def work() -> None:
        try:
            _render_pdf_now(html_doc, out_pdf)
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            errors.append(exc)

    worker = threading.Thread(target=work, name="resume-pdf", daemon=True)
    worker.start()
    worker.join()
    if errors:
        raise errors[0]

    if not out_pdf.exists() or out_pdf.stat().st_size < 500:
        raise RuntimeError(f"Resume PDF was not written correctly: {out_pdf}")
    return out_pdf
