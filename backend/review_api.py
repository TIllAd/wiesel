"""Read-only helpers for the nightly chat review (jobs/chat_review.py)."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
# FAU-Matrikelnummern are normally eight digits. Deliberately do not mask dates,
# years or arbitrary short numeric facts in the review text.
_MATRIKEL_RE = re.compile(r"\b\d{8}\b")


def clean_text(value: object, limit: int = 10_000) -> str:
    """Normalize externally returned chat text and remove direct identifiers."""
    text = " ".join(str(value or "").split())
    text = _EMAIL_RE.sub("[E-Mail entfernt]", text)
    text = _IP_RE.sub("[IP entfernt]", text)
    text = _MATRIKEL_RE.sub("[Matrikelnummer entfernt]", text)
    return text[:limit].rstrip()


_SUMMARY_NAME_RE = re.compile(r"^\d{4}-(?:\d{2}-\d{2}|W\d{2})$")


def load_summaries(reviews_dir: Path, limit: int = 30) -> list[dict[str, str]]:
    """Zusammenfassungen (reviews/YYYY-MM-DD.md oder weekly/YYYY-Www.md), neueste zuerst."""
    if not reviews_dir.exists():
        return []
    out = []
    for path in sorted(reviews_dir.glob("*.md"), reverse=True):
        if not _SUMMARY_NAME_RE.match(path.stem):
            continue
        out.append({"datum": path.stem, "markdown": path.read_text(encoding="utf-8", errors="replace")})
        if len(out) >= limit:
            break
    return out


def load_session_messages(db_path: Path, session_id: str) -> list[dict[str, str]]:
    """Return one session's transcript in chronological order, with identifiers masked."""
    if not db_path.exists():
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            """SELECT role, content, created_at FROM chat_messages
               WHERE session_id = ? ORDER BY datetime(created_at) ASC, id ASC""",
            (session_id,),
        ).fetchall()
        return [
            {"rolle": clean_text(role, 32), "text": clean_text(content), "zeitstempel": str(created_at)}
            for role, content, created_at in rows
        ]
    finally:
        conn.close()
