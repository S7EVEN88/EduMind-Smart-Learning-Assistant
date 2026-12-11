"""Safely copy the old local SQLite records into an existing EduMind account."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from database import db


def _mysql_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)


def _tables(source: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }


def migrate(source_path: Path, email: str) -> int:
    if not source_path.is_file():
        raise FileNotFoundError(f"Database SQLite tidak ditemukan: {source_path}")
    source = sqlite3.connect(source_path)
    source.row_factory = sqlite3.Row
    available = _tables(source)
    expected = {"tasks", "notes", "quizzes", "study_sessions", "chat_messages", "activity_logs"}
    if not expected.intersection(available):
        source.close()
        raise ValueError("Database sumber tidak berisi tabel EduMind yang dikenal.")

    with db.connection() as target:
        user = target.execute("SELECT id FROM users WHERE email = ? AND is_demo = 0", (email.strip().lower(),)).fetchone()
        if not user:
            source.close()
            raise ValueError("Akun tujuan tidak ditemukan. Daftar melalui website terlebih dahulu.")
        user_id = int(user["id"])
        source_key = hashlib.sha256(str(source_path.resolve()).casefold().encode("utf-8")).hexdigest()
        moved = 0

        def has_imported(table: str, record_id: Any) -> bool:
            return bool(target.execute(
                "SELECT 1 FROM legacy_imports WHERE user_id = ? AND source_key = ? AND source_table = ? AND source_id = ?",
                (user_id, source_key, table, str(record_id)),
            ).fetchone())

        def mark_imported(table: str, record_id: Any, target_id: int | None = None) -> None:
            target.execute(
                "INSERT INTO legacy_imports (user_id, source_key, source_table, source_id, target_id) VALUES (?, ?, ?, ?, ?)",
                (user_id, source_key, table, str(record_id), target_id),
            )

        for table in ("tasks", "notes", "study_sessions", "chat_messages", "activity_logs"):
            if table not in available:
                continue
            for row in source.execute(f"SELECT * FROM {table} ORDER BY id").fetchall():
                if has_imported(table, row["id"]):
                    continue
                record = dict(row)
                target_id = None
                if table == "tasks":
                    cursor = target.execute(
                        "INSERT INTO tasks (user_id, title, description, due_date, priority, status, is_demo, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (user_id, record["title"], record.get("description", ""), record.get("due_date"),
                         record.get("priority", "Sedang"), record.get("status", "Belum mulai"),
                         record.get("is_demo", 0), _mysql_datetime(record.get("created_at"))),
                    )
                    target_id = int(cursor.lastrowid)
                elif table == "notes":
                    cursor = target.execute(
                        "INSERT INTO notes (user_id, title, content, category, source_name, is_demo, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (user_id, record["title"], record.get("content", ""), record.get("category", "Umum"),
                         record.get("source_name"), record.get("is_demo", 0), _mysql_datetime(record.get("created_at")),
                         _mysql_datetime(record.get("updated_at"))),
                    )
                    target_id = int(cursor.lastrowid)
                elif table == "study_sessions":
                    cursor = target.execute(
                        "INSERT INTO study_sessions (user_id, subject, duration_minutes, session_type, started_at, completed_at, is_demo) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (user_id, record.get("subject", "Belajar mandiri"), record["duration_minutes"],
                         record.get("session_type", "Fokus"), _mysql_datetime(record["started_at"]),
                         _mysql_datetime(record["completed_at"]), record.get("is_demo", 0)),
                    )
                    target_id = int(cursor.lastrowid)
                elif table == "chat_messages":
                    if record.get("role") not in {"user", "assistant"}:
                        continue
                    cursor = target.execute(
                        "INSERT INTO chat_messages (user_id, role, content, is_demo, created_at) VALUES (?, ?, ?, ?, ?)",
                        (user_id, record["role"], record["content"], record.get("is_demo", 0),
                         _mysql_datetime(record.get("created_at"))),
                    )
                    target_id = int(cursor.lastrowid)
                elif table == "activity_logs":
                    target.execute(
                        "INSERT INTO activity_logs (user_id, activity_type, description, created_at, is_demo) VALUES (?, ?, ?, ?, ?)",
                        (user_id, record["activity_type"], record["description"],
                         _mysql_datetime(record.get("created_at")), record.get("is_demo", 0)),
                    )
                mark_imported(table, record["id"], target_id)
                moved += 1

        if "quizzes" in available:
            for row in source.execute("SELECT * FROM quizzes ORDER BY id").fetchall():
                if has_imported("quizzes", row["id"]):
                    continue
                record = dict(row)
                cursor = target.execute(
                    "INSERT INTO quizzes (user_id, category, score, total, is_demo, completed_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (user_id, record["category"], record["score"], record["total"],
                     record.get("is_demo", 0), _mysql_datetime(record.get("completed_at"))),
                )
                target_quiz_id = int(cursor.lastrowid)
                answers = json.loads(record.get("answers_json") or "[]")
                for answer in answers:
                    attempt = target.execute(
                        "INSERT INTO quiz_attempts (user_id, quiz_id, question_index, selected_index, correct_index) VALUES (?, ?, ?, ?, ?)",
                        (user_id, target_quiz_id, int(answer["question_index"]),
                         answer.get("selected_index"), int(answer["correct_index"])),
                    )
                    target.execute(
                        "INSERT INTO quiz_answers (attempt_id, selected_index, is_correct) VALUES (?, ?, ?)",
                        (attempt.lastrowid, answer.get("selected_index"),
                         int(answer.get("selected_index") == answer["correct_index"])),
                    )
                mark_imported("quizzes", row["id"], target_quiz_id)
                moved += 1

        source.close()
    return moved


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True, help="Email akun EduMind yang akan menerima data lama")
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parent.parent / "edumind.db")
    args = parser.parse_args()
    db.init_db()
    imported = migrate(args.source, args.email)
    print(f"Impor selesai: {imported} record baru. Data sumber SQLite tidak dihapus.")


if __name__ == "__main__":
    main()
