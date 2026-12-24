"""SQLite job store: remember every processed job so it is never repeated."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id     TEXT PRIMARY KEY,
    url        TEXT NOT NULL,
    company    TEXT,
    title      TEXT,
    status     TEXT NOT NULL,
    timestamp  TEXT NOT NULL,
    updated_at TEXT,
    error      TEXT,
    resume_path TEXT,
    apply_url  TEXT
);
"""

# Statuses that mean "this job is done, do not touch it again".
TERMINAL_STATUSES = frozenset(
    {
        "submitted",
        "submitted_unconfirmed",
        "sending",
        "skipped_already_applied",
        "dry_run_filled",
        "dry_run_declined",
        "skipped",
    }
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobStore:
    def __init__(self, db_file: Path) -> None:
        self.db_file = db_file
        db_file.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_file))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        try:                       # databases made by older versions
            self._conn.execute("ALTER TABLE jobs ADD COLUMN apply_url TEXT")
        except sqlite3.OperationalError:
            pass
        self._conn.commit()

    def sent(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM jobs WHERE status IN ('sending','submitted',"
            "'submitted_unconfirmed','skipped_already_applied')").fetchall()
        return [dict(row) for row in rows]

    def set_apply_url(self, job_id: str, apply_url: str) -> None:
        self._conn.execute("UPDATE jobs SET apply_url=? WHERE job_id=?", (apply_url, job_id))
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------ #
    def get(self, job_id: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        return dict(row) if row else None

    def upsert(
        self,
        job_id: str,
        url: str,
        company: str = "",
        title: str = "",
        status: str = "new",
        error: str = "",
        resume_path: str = "",
    ) -> None:
        existing = self.get(job_id)
        now = utc_now()
        if existing:
            self._conn.execute(
                """UPDATE jobs SET url=?, company=?, title=?, status=?,
                   updated_at=?, error=?, resume_path=? WHERE job_id=?""",
                (
                    url,
                    company or existing.get("company") or "",
                    title or existing.get("title") or "",
                    status,
                    now,
                    error or "",
                    resume_path or existing.get("resume_path") or "",
                    job_id,
                ),
            )
        else:
            self._conn.execute(
                """INSERT INTO jobs (job_id, url, company, title, status,
                   timestamp, updated_at, error, resume_path)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    job_id,
                    url,
                    company,
                    title,
                    status,
                    now,
                    now,
                    error,
                    resume_path,
                ),
            )
        self._conn.commit()

    def set_status(
        self, job_id: str, status: str, error: str = "", resume_path: str = ""
    ) -> None:
        row = self.get(job_id)
        if row is None:
            raise ValueError(f"job {job_id} not in database")
        self.upsert(
            job_id=job_id,
            url=row["url"],
            company=row["company"] or "",
            title=row["title"] or "",
            status=status,
            error=error,
            resume_path=resume_path,
        )

    def processed_ids(self) -> set[str]:
        rows = self._conn.execute(
            "SELECT job_id FROM jobs WHERE status IN "
            "({})".format(",".join("?" for _ in TERMINAL_STATUSES)),
            tuple(sorted(TERMINAL_STATUSES)),
        ).fetchall()
        return {row["job_id"] for row in rows}

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM jobs ORDER BY timestamp DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]
