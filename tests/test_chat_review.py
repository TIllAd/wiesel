"""Unit tests for the deterministic daily Wisdom chat-review job."""
from __future__ import annotations

import importlib.util
import inspect
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "backend" / "jobs" / "chat_review.py"


def load_module():
    spec = importlib.util.spec_from_file_location("chat_review_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def make_db(path: Path, now: datetime) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE sessions (id TEXT PRIMARY KEY, created_at DATETIME, last_accessed DATETIME);
        CREATE TABLE chat_messages (
            id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, created_at DATETIME
        );
        CREATE TABLE llm_usage (
            id INTEGER PRIMARY KEY, session_id TEXT, model TEXT, input_tokens INTEGER,
            output_tokens INTEGER, cache_creation_input_tokens INTEGER,
            cache_read_input_tokens INTEGER, estimated_cost_usd REAL, estimated_cost_eur REAL,
            latency_ms INTEGER, error_type TEXT, usage_type TEXT, created_at DATETIME
        );
        """
    )
    records = [
        ("complete", now - timedelta(hours=2), now - timedelta(hours=2)),
        ("active", now - timedelta(hours=1), now - timedelta(hours=1)),
        ("bot-only", now - timedelta(hours=2), now - timedelta(hours=2)),
        ("already-done", now - timedelta(hours=2), now - timedelta(hours=2)),
        ("old", now - timedelta(days=3), now - timedelta(days=3)),
    ]
    records = [(session_id, created.isoformat(sep=" "), accessed.isoformat(sep=" ")) for session_id, created, accessed in records]
    conn.executemany("INSERT INTO sessions VALUES (?, ?, ?)", records)
    messages = [
        (1, "complete", "user", "synthetic user message", now - timedelta(hours=2)),
        (2, "complete", "assistant", "synthetic bot response", now - timedelta(hours=2, minutes=-1)),
        (3, "active", "user", "still active", now - timedelta(minutes=10)),
        (4, "bot-only", "assistant", "no user message", now - timedelta(hours=2)),
        (5, "already-done", "user", "previously evaluated", now - timedelta(hours=2)),
        (6, "old", "user", "retrospective candidate", now - timedelta(days=3)),
    ]
    messages = [(message_id, session_id, role, content, created.isoformat(sep=" ")) for message_id, session_id, role, content, created in messages]
    conn.executemany("INSERT INTO chat_messages VALUES (?, ?, ?, ?, ?)", messages)
    conn.commit()
    conn.close()


class ChatReviewTests(unittest.TestCase):
    def test_selection_requires_inactive_session_user_message_and_new_state(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            now = datetime(2026, 10, 20, 12, 0, 0)
            db_path = Path(tmp) / "test.db"
            make_db(db_path, now)
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            selected = review.select_sessions(conn, {"already-done"}, now - timedelta(minutes=30))
            conn.close()

        self.assertEqual([session["id"] for session in selected], ["complete", "old"])

    def test_selection_since_limits_retrospective_run_by_last_message_date(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            now = datetime(2026, 10, 20, 12, 0, 0)
            db_path = Path(tmp) / "test.db"
            make_db(db_path, now)
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            selected = review.select_sessions(conn, set(), now - timedelta(minutes=30), datetime(2026, 10, 19))
            conn.close()

        self.assertEqual([session["id"] for session in selected], ["complete", "already-done"])

    def test_selection_since_includes_an_old_session_with_a_new_message(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            now = datetime(2026, 10, 20, 12, 0, 0)
            db_path = Path(tmp) / "test.db"
            make_db(db_path, now)
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO chat_messages VALUES (?, ?, ?, ?, ?)",
                (7, "old", "assistant", "follow-up after the cutoff", "2026-10-19 08:00:00"),
            )
            conn.commit()
            conn.row_factory = sqlite3.Row
            selected = review.select_sessions(conn, set(), now - timedelta(minutes=30), datetime(2026, 10, 19))
            conn.close()

        self.assertIn("old", [session["id"] for session in selected])

    def test_claude_request_kwargs_bind_to_installed_anthropic_messages_signature(self):
        review = load_module()
        import anthropic

        kwargs = review.claude_request_kwargs("synthetic prompt", max_tokens=420)
        inspect.signature(anthropic.resources.messages.Messages.create).bind(None, **kwargs)
        self.assertNotIn("temperature", kwargs)
        self.assertEqual(kwargs["output_config"]["effort"], "low")
        self.assertEqual(kwargs["thinking"], {"type": "disabled"})
        self.assertEqual(kwargs["output_config"]["format"]["type"], "json_schema")

    def test_state_round_trip_and_missing_state_are_safe(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertEqual(review.load_state(directory)["reviewed_session_ids"], [])
            review.save_state(directory, {"reviewed_session_ids": ["session-b", "session-a"]})
            self.assertEqual(review.load_state(directory)["reviewed_session_ids"], ["session-a", "session-b"])
            stored = json.loads((directory / "review_state.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["reviewed_session_ids"], ["session-a", "session-b"])

    def test_parse_json_response_accepts_string_or_string_list_excerpt_and_null_proposal(self):
        review = load_module()
        raw = """```json
        {"kategorie":"wissensluecke","schwere":2,"thema":"Frist","begruendung":"Antwort blieb vage.","kb_vorschlag":null,"auszug":["Kurzes Zitat eins", "Kurzes Zitat zwei"]}
        ```"""
        result = review.parse_json_response(raw)
        self.assertEqual(result["kategorie"], "wissensluecke")
        self.assertEqual(result["schwere"], 2)
        self.assertIsNone(result["kb_vorschlag"])
        self.assertEqual(result["auszug"], ["Kurzes Zitat eins", "Kurzes Zitat zwei"])
        single_excerpt = review.parse_json_response(
            '{"kategorie":"unauffaellig","schwere":0,"thema":"Keins","begruendung":"Unauffällig.","kb_vorschlag":null,"auszug":"Ein kurzes Zitat"}'
        )
        self.assertEqual(single_excerpt["auszug"], ["Ein kurzes Zitat"])

    def test_parse_json_response_rejects_invalid_json_with_raw_response(self):
        review = load_module()
        with self.assertRaises(review.ReviewJSONError) as error:
            review.parse_json_response("not json")
        self.assertEqual(error.exception.raw_response, "not json")
        with self.assertRaises(review.ReviewJSONError):
            review.parse_json_response('{"kategorie":"erfunden"}')
    def test_run_writes_external_artifacts_and_second_run_skips_reviewed_sessions(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            report_dir = root / "reports"
            now = datetime(2026, 10, 20, 12, 0, 0)
            make_db(db_path, now)
            calls = []

            def fake_evaluate(_conn, _conversation):
                calls.append("map")
                return {
                    "kategorie": "wissensluecke", "schwere": 1, "thema": "Testthema",
                    "begruendung": "Synthetic finding.", "kb_vorschlag": "Synthetic proposal.",
                    "auszug": "Synthetic quote.",
                }, {"input_tokens": 10, "output_tokens": 5, "cost_eur": 0.001}

            review.evaluate_session = fake_evaluate
            review.reduce_review = lambda _conn, _items, _count, _categories: ("# Kurzüberblick\nSynthetischer Test.", {"input_tokens": 5, "output_tokens": 4, "cost_eur": 0.002})
            previous = os.environ.get("CHAT_REVIEW_SUMMARY")
            os.environ["CHAT_REVIEW_SUMMARY"] = "1"
            try:
                first = review.run_review(db_path, report_dir, since=datetime(2026, 10, 20), now=now)
                second = review.run_review(db_path, report_dir, since=datetime(2026, 10, 20), now=now + timedelta(minutes=1))
            finally:
                if previous is None:
                    os.environ.pop("CHAT_REVIEW_SUMMARY", None)
                else:
                    os.environ["CHAT_REVIEW_SUMMARY"] = previous

            self.assertEqual(first["reviewed"], 2)
            self.assertEqual(second["selected"], 0)
            self.assertEqual(calls, ["map", "map"])
            self.assertTrue((report_dir / "evaluations" / "2026-10-20.jsonl").exists())
            report = (report_dir / "reviews" / "2026-10-20.md").read_text(encoding="utf-8")
            self.assertIn("Tokenverbrauch dieses Laufs", report)
            self.assertIn("Geschätzte Kosten dieses Laufs", report)

    def test_summary_is_disabled_by_default_after_individual_evaluations(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            report_dir = root / "reports"
            now = datetime(2026, 10, 20, 12, 0, 0)
            make_db(db_path, now)
            review.evaluate_session = lambda _conn, _conversation: (
                {"kategorie": "wissensluecke", "schwere": 1, "thema": "Test", "begruendung": "Fund.", "kb_vorschlag": None, "auszug": []},
                {"input_tokens": 1, "output_tokens": 1, "cost_eur": 0.0},
            )
            review.reduce_review = lambda *_args: self.fail("Reduce darf bei CHAT_REVIEW_SUMMARY=0 nicht laufen")

            previous = os.environ.get("CHAT_REVIEW_SUMMARY")
            os.environ["CHAT_REVIEW_SUMMARY"] = "0"
            try:
                result = review.run_review(db_path, report_dir, since=datetime(2026, 10, 20), now=now)
            finally:
                if previous is None:
                    os.environ.pop("CHAT_REVIEW_SUMMARY", None)
                else:
                    os.environ["CHAT_REVIEW_SUMMARY"] = previous

            self.assertEqual(result["reviewed"], 2)
            self.assertIsNone(result["report_path"])
            self.assertFalse((report_dir / "reviews" / "2026-10-20.md").exists())

    def test_reduce_prompt_receives_code_calculated_category_counts(self):
        review = load_module()
        prompt = review.reduce_prompt(
            [{"session_id": "one", "bewertung": {"kategorie": "wissensluecke"}}],
            3,
            {"wissensluecke": 2, "unauffaellig": 1},
        )

        self.assertIn("Bewertungen heute: 3", prompt)
        self.assertIn("wissensluecke=2", prompt)
        self.assertIn("unauffaellig=1", prompt)

    def test_optional_summary_uses_3000_tokens(self):
        review = load_module()
        captured = {}

        def fake_claude(_conn, _prompt, *, max_tokens, schema):
            captured.update(max_tokens=max_tokens, schema=schema)
            return "# Kurzüberblick", {"input_tokens": 0, "output_tokens": 0, "cost_eur": 0.0}

        review.claude_text = fake_claude
        review.reduce_review(None, [], 0, {})
        self.assertEqual(captured, {"max_tokens": 3000, "schema": None})

    def test_dry_run_loads_job_written_state_and_excludes_reviewed_sessions(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            report_dir = root / "reports"
            now = datetime(2026, 10, 20, 12, 0, 0)
            make_db(db_path, now)
            review.save_state(
                report_dir,
                {"reviewed_session_ids": ["complete"], "reported_dates": ["2026-10-19"]},
            )

            result = review.run_review(db_path, report_dir, dry_run=True, now=now)
            persisted = json.loads((report_dir / "review_state.json").read_text(encoding="utf-8"))

        self.assertEqual(persisted["reviewed_session_ids"], ["complete"])
        self.assertNotIn("complete", result["session_ids"])
        self.assertEqual(result["session_ids"], ["already-done", "old"])

    def test_failed_session_is_not_saved_in_state_and_is_selected_again(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            report_dir = root / "reports"
            now = datetime(2026, 10, 20, 12, 0, 0)
            make_db(db_path, now)
            review.evaluate_session = lambda _conn, _conversation: (_ for _ in ()).throw(review.ReviewJSONError("bad json"))

            with self.assertRaises(review.AllEvaluationsFailed):
                review.run_review(db_path, report_dir, since=datetime(2026, 10, 20), now=now)
            state = review.load_state(report_dir)
            second = review.run_review(db_path, report_dir, since=datetime(2026, 10, 20), dry_run=True, now=now)

        self.assertEqual(state["reviewed_session_ids"], [])
        self.assertEqual(second["selected"], 2)

    def test_review_json_error_jsonl_contains_truncated_raw_model_response(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            report_dir = root / "reports"
            now = datetime(2026, 10, 20, 12, 0, 0)
            make_db(db_path, now)
            raw = "x" * 700
            review.evaluate_session = lambda _conn, _conversation: (_ for _ in ()).throw(
                review.ReviewJSONError("invalid schema", raw_response=raw)
            )

            with self.assertRaises(review.AllEvaluationsFailed):
                review.run_review(db_path, report_dir, since=datetime(2026, 10, 20), now=now)
            records = [
                json.loads(line)
                for line in (report_dir / "evaluations" / "2026-10-20.jsonl").read_text(encoding="utf-8").splitlines()
            ]

        self.assertTrue(all(record["status"] == "error" for record in records))
        self.assertTrue(all(record["raw_response"] == raw[:500] for record in records))

    def test_non_transient_type_error_aborts_without_retrying_each_session(self):
        review = load_module()
        calls = []

        def broken_claude(_conn, _prompt, *, max_tokens):
            self.assertEqual(max_tokens, 900)
            calls.append("call")
            raise TypeError("unsupported keyword")

        review.claude_text = broken_claude
        with self.assertRaises(TypeError):
            review.evaluate_session(None, "synthetic conversation")

        self.assertEqual(calls, ["call"])

    def test_fatal_error_stops_run_after_first_session_without_state_update(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            report_dir = root / "reports"
            now = datetime(2026, 10, 20, 12, 0, 0)
            make_db(db_path, now)
            calls = []

            def broken_evaluate(_conn, _conversation):
                calls.append("map")
                raise TypeError("unsupported keyword")

            review.evaluate_session = broken_evaluate
            with self.assertRaises(review.FatalReviewError):
                review.run_review(db_path, report_dir, since=datetime(2026, 10, 20), now=now)

            state = review.load_state(report_dir)

        self.assertEqual(calls, ["map"])
        self.assertEqual(state["reviewed_session_ids"], [])


if __name__ == "__main__":
    unittest.main()


class WeeklySummaryTests(unittest.TestCase):
    def test_weekly_summary_counts_week_and_previous_week(self):
        review = load_module()
        captured = {}

        def fake_claude(_conn, prompt, *, max_tokens, schema):
            captured["prompt"] = prompt
            return "# Die Woche in Zahlen\nok [[chat:abc]]", {"cost_eur": 0.01}

        review.claude_text = fake_claude
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            now = datetime(2026, 11, 30, 4, 0)
            def write(day, items):
                path = directory / "evaluations" / f"{day}.jsonl"
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as f:
                    for sid, kat in items:
                        f.write(json.dumps({"session_id": sid, "status": "ok", "bewertung": {"kategorie": kat}}) + "\n")
            write("2026-11-25", [("a", "wissensluecke"), ("b", "unauffaellig")])
            write("2026-11-30", [("c", "wissensluecke")])
            write("2026-11-20", [("old", "kurios")])
            db = directory / "db.sqlite"
            sqlite3.connect(db).close()
            result = review.run_weekly(db, directory, now=now)
            self.assertEqual(result["label"], "2026-W48")
            self.assertEqual(result["chats"], 3)
            self.assertIn("Bewertete Chats diese Woche: 3 (Vorwoche: 1)", captured["prompt"])
            self.assertIn("[[chat:<Session-ID>]]", captured["prompt"])
            self.assertTrue((directory / "weekly" / "2026-W48.md").exists())

    def test_summaries_api_lists_weekly_files(self):
        from backend.review_api import load_summaries
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "2026-W48.md").write_text("w", encoding="utf-8")
            (d / "2026-W47.md").write_text("v", encoding="utf-8")
            (d / "notes.md").write_text("x", encoding="utf-8")
            self.assertEqual([s["datum"] for s in load_summaries(d)], ["2026-W48", "2026-W47"])


class WeeklyDueSectionTests(unittest.TestCase):
    def test_weekly_without_chats_still_lists_overdue_files(self):
        review = load_module()
        review.claude_text = lambda *a, **k: self.fail("ohne Chats kein Claude-Aufruf")
        with tempfile.TemporaryDirectory() as tmp:
            kb = Path(tmp) / "kb"; kb.mkdir()
            (kb / "alt.md").write_text("---\npruefen_bis: 2026-01-31\n---\n# Termine WS\nx", encoding="utf-8")
            os.environ["WISDOM_KB_DIR"] = str(kb)
            try:
                result = review.run_weekly(Path(tmp) / "db.sqlite", Path(tmp) / "rep", now=datetime(2026, 2, 2, 4, 0))
            finally:
                os.environ.pop("WISDOM_KB_DIR", None)
            text = Path(result["report_path"]).read_text(encoding="utf-8")
            self.assertIn("Überfällig (1)", text)
            self.assertIn("Termine WS", text)

    def test_weekly_mail_goes_to_team_with_editor_links(self):
        review = load_module()
        import smtplib
        sent = []

        class FakeSMTP:
            def __init__(self, host, port, timeout=None): sent.append(("connect", host, port))
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def starttls(self, context=None): sent.append(("starttls",))
            def login(self, user, pw): sent.append(("login", user))
            def send_message(self, msg): sent.append(("msg", msg))

        env = {"SMTP_USER": "wisdom-noreply@fau.de", "SMTP_PASSWORD": "x", "MAIL_TO": "team@fau.de"}
        with tempfile.TemporaryDirectory() as tmp:
            kb = Path(tmp) / "kb"; kb.mkdir()
            (kb / "alt.md").write_text("---\npruefen_bis: 2026-01-31\n---\n# Termine WS\nx", encoding="utf-8")
            old_smtp = smtplib.SMTP
            smtplib.SMTP = FakeSMTP
            os.environ.update(env, WISDOM_KB_DIR=str(kb))
            try:
                result = review.run_weekly(Path(tmp) / "db.sqlite", Path(tmp) / "rep", now=datetime(2026, 2, 2, 4, 0))
            finally:
                smtplib.SMTP = old_smtp
                for k in list(env) + ["WISDOM_KB_DIR"]:
                    os.environ.pop(k, None)
        self.assertTrue(result["mail"])
        self.assertEqual(sent[0], ("connect", "smtp-auth.fau.de", 587))
        self.assertIn(("starttls",), sent)
        msg = sent[-1][1]
        self.assertEqual(msg["To"], "team@fau.de")
        self.assertIn("1 überfällig", msg["Subject"])
        body = msg.get_content()
        self.assertIn("Termine WS", body)
        self.assertIn("/internal/knowledge-base.html#alt.md", body)

    def test_weekly_without_mail_config_sends_nothing(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            result = review.run_weekly(Path(tmp) / "db.sqlite", Path(tmp) / "rep", now=datetime(2026, 2, 2, 4, 0))
        self.assertFalse(result.get("mail"))

    def test_weekly_lists_files_whose_dates_are_all_past(self):
        review = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            kb = Path(tmp) / "kb"; kb.mkdir()
            (kb / "alt.md").write_text("---\npruefen_bis: 2027-08-31\n---\n# Hochschulsport\nAnmeldung bis 15.03.2026", encoding="utf-8")
            os.environ["WISDOM_KB_DIR"] = str(kb)
            try:
                text = review.due_section(datetime(2026, 12, 7, 4, 0))
            finally:
                os.environ.pop("WISDOM_KB_DIR", None)
            self.assertIn("Alle Termine im Text vorbei (1)", text)
            self.assertIn("Hochschulsport", text)
            self.assertIn("15.03.2026", text)


class RetentionTests(unittest.TestCase):
    def test_old_evaluations_and_reviews_are_deleted_after_30_days(self):
        review = load_module()
        import time
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for sub in ("evaluations", "reviews", "weekly"):
                (base / sub).mkdir()
                old, new = base / sub / "alt.md", base / sub / "neu.md"
                old.write_text("x"); new.write_text("x")
                t = time.time() - 40 * 86400
                os.utime(old, (t, t))
            review.prune_old_files(base, datetime.now())
            self.assertFalse((base / "evaluations" / "alt.md").exists())
            self.assertFalse((base / "reviews" / "alt.md").exists())
            self.assertTrue((base / "weekly" / "alt.md").exists())  # Wochenübersicht: 180 Tage
            self.assertTrue((base / "reviews" / "neu.md").exists())
