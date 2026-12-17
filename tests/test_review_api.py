"""Unit tests for the file-backed chat-review API helpers."""
from __future__ import annotations

import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "backend" / "review_api.py"


def load_module():
    spec = importlib.util.spec_from_file_location("review_api_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class ReviewApiTests(unittest.TestCase):
    def test_load_session_messages_masks_email_and_matrikelnummer(self):
        review_api = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "wiesel.db"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, created_at DATETIME)")
            conn.execute("INSERT INTO chat_messages VALUES (1, 'case-1', 'user', 'Mail test@example.org, Matrikelnummer 12345678', '2026-11-04 08:00:00')")
            conn.execute("INSERT INTO chat_messages VALUES (2, 'case-1', 'assistant', 'Antwort', '2026-11-04 08:01:00')")
            conn.commit()
            conn.close()

            result = review_api.load_session_messages(db_path, "case-1")

        self.assertEqual(result[0]["rolle"], "user")
        self.assertEqual(result[0]["text"], "Mail [E-Mail entfernt], Matrikelnummer [Matrikelnummer entfernt]")
        self.assertEqual(result[1]["zeitstempel"], "2026-11-04 08:01:00")


if __name__ == "__main__":
    unittest.main()
