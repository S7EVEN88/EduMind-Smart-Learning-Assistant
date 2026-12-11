from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from database import db
from services import ai_service, pdf_service
from services.quiz_service import score_answers

TEST_SCHEMA = """
CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT UNIQUE, password_hash TEXT, is_demo INTEGER);
CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, title TEXT, description TEXT, due_date TEXT, priority TEXT, status TEXT, is_demo INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, title TEXT, content TEXT, category TEXT, source_name TEXT, is_demo INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE quizzes (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, category TEXT, score INTEGER, total INTEGER, is_demo INTEGER, completed_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE quiz_questions (id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT, question TEXT, question_hash TEXT, options_json TEXT, correct_index INTEGER, explanation TEXT);
CREATE TABLE quiz_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, quiz_id INTEGER, question_index INTEGER, selected_index INTEGER, correct_index INTEGER);
CREATE TABLE quiz_answers (id INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id INTEGER, question_id INTEGER, selected_index INTEGER, is_correct INTEGER);
CREATE TABLE study_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, subject TEXT, duration_minutes INTEGER, session_type TEXT, started_at TEXT, completed_at TEXT, is_demo INTEGER);
CREATE TABLE chat_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, role TEXT, content TEXT, is_demo INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE activity_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, activity_type TEXT, description TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, is_demo INTEGER);
CREATE TABLE legacy_imports (user_id INTEGER, source_key TEXT, source_table TEXT, source_id TEXT, target_id INTEGER, PRIMARY KEY (user_id, source_key, source_table, source_id));
"""


class SQLiteTestConnection:
    def __init__(self, path: Path):
        self.raw = sqlite3.connect(path)
        self.raw.row_factory = sqlite3.Row

    def execute(self, query, params=()):
        return self.raw.execute(query, self._adapt(params))

    def executemany(self, query, params):
        return self.raw.executemany(query, [self._adapt(row) for row in params])

    @staticmethod
    def _adapt(params):
        return tuple(value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat() if isinstance(value, date) else value for value in params)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        setup = sqlite3.connect(self.db_path)
        setup.executescript(TEST_SCHEMA)
        setup.execute("INSERT INTO users (id, name, email, is_demo) VALUES (1, 'A', 'a@example.test', 0)")
        setup.execute("INSERT INTO users (id, name, email, is_demo) VALUES (2, 'B', 'b@example.test', 0)")
        setup.execute("INSERT INTO users (id, name, email, is_demo) VALUES (3, 'Expo', 'expo@example.test', 1)")
        setup.commit()
        setup.close()

        @contextmanager
        def fake_connection():
            conn = SQLiteTestConnection(self.db_path)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

        self.connection_patcher = patch.object(db, "connection", fake_connection)
        self.connection_patcher.start()
        db.set_current_user(1)

    def tearDown(self) -> None:
        db.clear_current_user()
        self.connection_patcher.stop()
        self.temp_dir.cleanup()

    def test_user_scoped_task_crud_and_parameterized_title(self) -> None:
        task_id = db.create_task("Quiz'; DROP TABLE tasks;--", "review", date.today().isoformat(), "Tinggi")
        db.set_current_user(2)
        self.assertEqual(db.list_tasks(), [])
        db.set_current_user(1)
        self.assertEqual(db.list_tasks()[0]["id"], task_id)
        db.update_task(task_id, "Quiz selesai", "", None, "Sedang", "Selesai")
        self.assertEqual(db.list_tasks()[0]["status"], "Selesai")
        db.delete_task(task_id)
        self.assertEqual(db.list_tasks(), [])

    def test_notes_crud_and_user_isolation(self) -> None:
        note_id = db.save_note("Aljabar", "Variabel dan persamaan")
        self.assertEqual(len(db.search_notes("persamaan")), 1)
        db.save_note("Aljabar dasar", "Persamaan linear", note_id=note_id)
        self.assertEqual(db.search_notes("dasar")[0]["id"], note_id)
        db.set_current_user(2)
        self.assertEqual(db.search_notes(), [])
        with self.assertRaises(ValueError):
            db.save_note("Bukan milikmu", "tidak boleh", note_id=note_id)
        db.set_current_user(1)
        db.delete_note(note_id)
        self.assertEqual(db.search_notes(), [])

    def test_chat_history_and_clear_are_scoped_to_active_user(self) -> None:
        db.save_chat_message("user", "Pertanyaan pengguna pertama")
        db.set_current_user(2)
        db.save_chat_message("user", "Pertanyaan pengguna kedua")
        self.assertEqual([message["content"] for message in db.list_chat_messages()], ["Pertanyaan pengguna kedua"])
        db.clear_chat_history()
        self.assertEqual(db.list_chat_messages(), [])
        db.set_current_user(1)
        self.assertEqual([message["content"] for message in db.list_chat_messages()], ["Pertanyaan pengguna pertama"])

    def test_demo_seed_is_idempotent_and_reset_preserves_personal_rows(self) -> None:
        db.set_current_user(3)
        db.create_task("Tugas pribadi")
        db.seed_demo_data()
        count_after_seed = len(db.list_tasks())
        db.seed_demo_data()
        self.assertEqual(len(db.list_tasks()), count_after_seed)
        demo_task = next(task for task in db.list_tasks() if task["is_demo"])
        db.update_task(demo_task["id"], demo_task["title"], demo_task["description"], demo_task["due_date"], demo_task["priority"], "Selesai")
        db.reset_demo_data()
        self.assertEqual([task["title"] for task in db.list_tasks()], ["Tugas pribadi"])
        db.set_current_user(1)
        with self.assertRaises(ValueError):
            db.reset_demo_data()

    def test_quiz_history_and_dashboard_statistics(self) -> None:
        for offset in range(3):
            end = datetime.combine(date.today() - timedelta(days=offset), datetime.min.time()).replace(hour=15)
            db.save_study_session("Biologi", 25, end - timedelta(minutes=25), end)
        db.save_quiz_attempt("Python", 4, 5, [{"question_index": 0, "selected_index": 1, "correct_index": 1}])
        values = db.get_dashboard_data()
        self.assertEqual(values["study_minutes"], 75)
        self.assertEqual(values["streak"], 3)
        self.assertEqual(values["quiz_average"], 80.0)
        self.assertEqual(values["sessions"], 3)
        self.assertEqual(len(values["subjects"]), 1)
        self.assertEqual(values["subjects"][0]["subject"], "Biologi")
        self.assertEqual(values["subjects"][0]["sessions"], 3)
        self.assertEqual(values["subjects"][0]["minutes"], 75)
        self.assertEqual(values["quiz_history"][0]["category"], "Python")
        self.assertEqual(values["quiz_history"][0]["score_pct"], 80.0)
        self.assertEqual(db.list_quiz_attempts()[0]["category"], "Python")

    def test_password_hash_and_authentication(self) -> None:
        user_id = db.create_user("New Student", "student@example.test", "strong-pass-123")
        self.assertGreater(user_id, 0)
        user = db.authenticate_user("STUDENT@example.test", "strong-pass-123")
        self.assertEqual(user["name"], "New Student")
        self.assertNotIn("password_hash", user)
        self.assertIsNone(db.authenticate_user("student@example.test", "wrong-password"))
        conn = sqlite3.connect(self.db_path)
        stored_hash = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()[0]
        conn.close()
        self.assertNotEqual(stored_hash, "strong-pass-123")


class LegacyMigrationTests(unittest.TestCase):
    def test_migration_is_repeatable_and_keeps_source(self) -> None:
        from database.migrate_legacy_sqlite import migrate

        with tempfile.TemporaryDirectory() as temp_dir:
            target_path = Path(temp_dir) / "target.db"
            source_path = Path(temp_dir) / "legacy.db"
            target_seed = sqlite3.connect(target_path)
            target_seed.executescript(TEST_SCHEMA)
            target_seed.execute("INSERT INTO users (id, name, email, is_demo) VALUES (1, 'A', 'a@example.test', 0)")
            target_seed.commit()
            target_seed.close()
            source_seed = sqlite3.connect(source_path)
            source_seed.executescript(
                "CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, description TEXT, due_date TEXT, priority TEXT, status TEXT, is_demo INTEGER, created_at TEXT);"
                "CREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT, content TEXT, source_name TEXT, is_demo INTEGER, created_at TEXT, updated_at TEXT);"
                "CREATE TABLE quizzes (id INTEGER PRIMARY KEY, category TEXT, score INTEGER, total INTEGER, answers_json TEXT, is_demo INTEGER, completed_at TEXT);"
                "CREATE TABLE study_sessions (id INTEGER PRIMARY KEY, subject TEXT, duration_minutes INTEGER, session_type TEXT, started_at TEXT, completed_at TEXT, is_demo INTEGER);"
                "CREATE TABLE chat_messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT, is_demo INTEGER, created_at TEXT);"
                "CREATE TABLE activity_logs (id INTEGER PRIMARY KEY, activity_type TEXT, description TEXT, created_at TEXT, is_demo INTEGER);"
            )
            source_seed.execute("INSERT INTO tasks VALUES (1, 'Legacy task', '', NULL, 'Sedang', 'Belum mulai', 0, '2026-10-30 12:00:00')")
            source_seed.execute("INSERT INTO notes VALUES (1, 'Legacy note', 'content', NULL, 0, '2026-10-30 12:00:00', '2026-10-30 12:00:00')")
            source_seed.execute("INSERT INTO quizzes VALUES (1, 'Python', 1, 1, ?, 0, '2026-10-30 12:00:00')", (json.dumps([{"question_index": 0, "selected_index": 1, "correct_index": 1}]),))
            source_seed.commit()
            source_seed.close()
            @contextmanager
            def fake_connection():
                conn = SQLiteTestConnection(target_path)
                try:
                    yield conn
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.close()
            with patch.object(db, "connection", fake_connection):
                self.assertEqual(migrate(source_path, "a@example.test"), 3)
                self.assertEqual(migrate(source_path, "a@example.test"), 0)
            target = sqlite3.connect(target_path)
            source = sqlite3.connect(source_path)
            self.assertEqual(target.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
            self.assertEqual(target.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 1)
            self.assertEqual(target.execute("SELECT COUNT(*) FROM quizzes").fetchone()[0], 1)
            self.assertEqual(target.execute("SELECT COUNT(*) FROM quiz_answers").fetchone()[0], 1)
            self.assertEqual(source.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
            target.close()
            source.close()


class QuizScoringTests(unittest.TestCase):
    def test_score_counts_only_correct_answers(self) -> None:
        questions = [
            {"options": ["a", "b"], "answer": 1},
            {"options": ["x", "y", "z"], "answer": 0},
            {"options": ["true", "false"], "answer": 0},
        ]
        self.assertEqual(score_answers(questions, {0: 1, 1: 2, 2: 0}), 2)

    def test_score_rejects_incomplete_or_invalid_answers(self) -> None:
        questions = [{"options": ["a", "b"], "answer": 1}]
        with self.assertRaises(ValueError):
            score_answers(questions, {})
        with self.assertRaises(ValueError):
            score_answers(questions, {0: 3})


class ServiceTests(unittest.TestCase):
    def test_api_key_uses_session_key_before_environment(self) -> None:
        with patch("services.ai_service.st.session_state", {"gemini_api_key_session": " session-key "}), patch.dict(
            os.environ, {"GEMINI_API_KEY": "environment-key"}
        ):
            self.assertEqual(ai_service._api_key(), "session-key")

    def test_api_key_reads_project_env_file_when_environment_is_empty(self) -> None:
        with (
            patch("services.ai_service.st.session_state", {}),
            patch("services.ai_service.st.secrets", {}),
            patch("services.ai_service.dotenv_values", return_value={"GEMINI_API_KEY": " file-key "}),
            patch.dict(os.environ, {"GEMINI_API_KEY": ""}),
        ):
            self.assertEqual(ai_service._api_key(), "file-key")

    def test_ai_reports_missing_api_key_explicitly(self) -> None:
        with patch("services.ai_service._api_key", return_value=None), patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            with self.assertRaisesRegex(RuntimeError, "belum dikonfigurasi"):
                ai_service.ask_assistant("Jelaskan variabel Python")

    def test_generate_reply_streams_with_only_last_twenty_history_messages(self) -> None:
        client = MagicMock()
        client.__enter__.return_value = client
        client.models.generate_content_stream.return_value = [
            SimpleNamespace(text="Jawaban "),
            SimpleNamespace(text="bertahap."),
        ]
        history = [
            {"role": "user" if index % 2 == 0 else "assistant", "content": f"Pesan {index}"}
            for index in range(ai_service.MAX_HISTORY_MESSAGES + 5)
        ]

        with patch.object(ai_service, "_api_key", return_value="test-key"), patch.object(
            ai_service, "_client", return_value=client
        ):
            result = list(ai_service.generate_reply(history, "Pertanyaan baru"))

        self.assertEqual(result, ["Jawaban ", "bertahap."])
        request = client.models.generate_content_stream.call_args.kwargs
        self.assertEqual(request["model"], "gemini-3.5-flash-lite")
        self.assertEqual(len(request["contents"]), ai_service.MAX_HISTORY_MESSAGES - 1)
        self.assertTrue(request["contents"][-1].parts[0].text.endswith("Pertanyaan baru"))
        config = request["config"]
        self.assertEqual(config.system_instruction, ai_service.SYSTEM_INSTRUCTION)
        self.assertIsNone(config.temperature)
        self.assertEqual(config.thinking_config.thinking_level, ai_service.types.ThinkingLevel.MINIMAL)

    def test_generate_reply_merges_unanswered_user_messages(self) -> None:
        client = MagicMock()
        client.__enter__.return_value = client
        client.models.generate_content_stream.return_value = [SimpleNamespace(text="Jawaban.")]
        history = [
            {"role": "user", "content": "Pertanyaan yang gagal pertama"},
            {"role": "user", "content": "Pertanyaan yang gagal kedua"},
        ]

        with patch.object(ai_service, "_api_key", return_value="test-key"), patch.object(
            ai_service, "_client", return_value=client
        ):
            list(ai_service.generate_reply(history, "Pertanyaan baru"))

        contents = client.models.generate_content_stream.call_args.kwargs["contents"]
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0].role, "user")
        self.assertIn("Pertanyaan yang gagal pertama", contents[0].parts[0].text)
        self.assertIn("Pertanyaan yang gagal kedua", contents[0].parts[0].text)
        self.assertIn("Pertanyaan baru", contents[0].parts[0].text)

    def test_generate_reply_rejects_missing_key_and_overlong_input(self) -> None:
        with patch.object(ai_service, "_api_key", return_value=None):
            with self.assertRaisesRegex(ai_service.GeminiServiceError, "belum dikonfigurasi"):
                list(ai_service.generate_reply([], "Jelaskan materi"))
        with self.assertRaisesRegex(ValueError, "4000 karakter"):
            list(ai_service.generate_reply([], "x" * (ai_service.MAX_INPUT_CHARS + 1)))

    def test_api_errors_are_friendly_and_logged_without_api_key(self) -> None:
        api_key = "test-secret-key"
        invalid_key_error = RuntimeError(f"API key={api_key} is not valid")
        invalid_key_error.code = 403
        invalid_key_error.status = "PERMISSION_DENIED"
        with self.assertLogs(ai_service.logger, level="ERROR") as captured:
            mapped_error = ai_service._api_error(invalid_key_error, api_key)
        self.assertEqual(mapped_error.category, "invalid_key")
        self.assertNotIn(api_key, "\n".join(captured.output))

        quota_error = RuntimeError("quota exceeded")
        quota_error.code = 429
        quota_error.status = "RESOURCE_EXHAUSTED"
        self.assertEqual(ai_service._api_error(quota_error, api_key).category, "quota")
        model_error = RuntimeError("model not found")
        model_error.code = 404
        model_error.status = "NOT_FOUND"
        self.assertEqual(ai_service._api_error(model_error, api_key).category, "model_unavailable")
        self.assertEqual(
            ai_service._transport_error(TimeoutError("timed out"), api_key).category,
            "timeout",
        )
        self.assertEqual(
            ai_service._transport_error(ai_service.httpx.RequestError("connection lost"), api_key).category,
            "network",
        )

    def test_pdf_extracts_text_and_rejects_invalid_files(self) -> None:
        import pymupdf

        document = pymupdf.open()
        page = document.new_page()
        page.insert_text((72, 72), "EduMind menyimpan catatan belajar.")
        data = document.tobytes()
        document.close()
        self.assertIn("catatan belajar", pdf_service.extract_pdf_text(data).lower())
        with self.assertRaises(ValueError):
            pdf_service.extract_pdf_text(b"bukan file PDF")


if __name__ == "__main__":
    unittest.main()
