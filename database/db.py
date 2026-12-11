"""Parameterized, user-scoped MariaDB access layer for EduMind."""

from __future__ import annotations

import contextvars
import hashlib
import json
import os
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

import bcrypt
import mysql.connector
from dotenv import load_dotenv
from mysql.connector.connection import MySQLConnection

load_dotenv()
ROOT = Path(__file__).resolve().parent.parent
_current_user_id: contextvars.ContextVar[int | None] = contextvars.ContextVar("edumind_user_id", default=None)


class DatabaseConnection:
    """Keep SQL parameter style and cursor behavior consistent for the app."""

    def __init__(self, raw: MySQLConnection):
        self.raw = raw

    def execute(self, query: str, params: tuple[Any, ...] | list[Any] = ()):
        cursor = self.raw.cursor(dictionary=True, buffered=True)
        cursor.execute(query.replace("?", "%s"), params)
        return DatabaseCursor(cursor)

    def executemany(self, query: str, params: list[tuple[Any, ...]]):
        cursor = self.raw.cursor()
        cursor.executemany(query.replace("?", "%s"), params)
        return cursor

    def commit(self) -> None:
        self.raw.commit()

    def rollback(self) -> None:
        self.raw.rollback()

    def close(self) -> None:
        self.raw.close()


class DatabaseCursor:
    def __init__(self, cursor):
        self.cursor = cursor

    @property
    def lastrowid(self):
        return self.cursor.lastrowid

    @property
    def rowcount(self):
        return self.cursor.rowcount

    def fetchone(self):
        row = self.cursor.fetchone()
        return _normalize_row(row) if row else None

    def fetchall(self):
        return [_normalize_row(row) for row in self.cursor.fetchall()]


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value.isoformat(sep=" ") if isinstance(value, datetime)
        else value.isoformat() if isinstance(value, date)
        else value
        for key, value in row.items()
    }


@contextmanager
def connection() -> Iterator[DatabaseConnection]:
    try:
        raw = mysql.connector.connect(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", "3306")),
            database=os.getenv("DB_NAME", "edumind_db"),
            user=os.getenv("DB_USER", "edumind_user"),
            password=os.getenv("DB_PASSWORD", ""),
            connection_timeout=5,
            autocommit=False,
        )
    except mysql.connector.Error as exc:
        raise RuntimeError(
            "Tidak dapat terhubung ke MariaDB. Pastikan MySQL XAMPP aktif, "
            "database edumind_db sudah diimpor, dan pengaturan DB_* di .env benar."
        ) from exc
    conn = DatabaseConnection(raw)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _owner() -> int:
    user_id = _current_user_id.get()
    if user_id is None:
        raise RuntimeError("Sesi pengguna tidak ditemukan. Silakan login kembali.")
    return user_id


def _require_demo_owner(conn: DatabaseConnection, user_id: int) -> None:
    user = conn.execute("SELECT is_demo FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user or not user["is_demo"]:
        raise ValueError("Aksi demo hanya tersedia pada akun demo expo.")


def set_current_user(user_id: int) -> None:
    if user_id < 1:
        raise ValueError("ID pengguna tidak valid.")
    _current_user_id.set(user_id)


def clear_current_user() -> None:
    _current_user_id.set(None)


def init_db() -> None:
    try:
        with connection() as conn:
            conn.execute("SELECT id FROM users LIMIT 0").fetchone()
            seed_quiz_questions(conn)
    except mysql.connector.Error as exc:
        raise RuntimeError(
            "Schema EduMind belum terpasang atau tidak dapat diakses. "
            "Pilih edumind_db di phpMyAdmin dan impor database/edumind_db.sql."
        ) from exc


def seed_quiz_questions(conn: DatabaseConnection | None = None) -> None:
    question_data = json.loads((ROOT / "data" / "quiz_questions.json").read_text(encoding="utf-8"))
    owns_connection = conn is None
    active = conn
    if owns_connection:
        with connection() as opened:
            _insert_questions(opened, question_data)
        return
    _insert_questions(active, question_data)


def _insert_questions(conn: DatabaseConnection, question_data: dict[str, list[dict[str, Any]]]) -> None:
    query = (
        "INSERT IGNORE INTO quiz_questions "
        "(category, question, question_hash, options_json, correct_index, explanation) "
        "VALUES (?, ?, ?, ?, ?, ?)"
    )
    rows = []
    for category, questions in question_data.items():
        for question in questions:
            digest = hashlib.sha256(f"{category}\0{question['question']}".encode("utf-8")).hexdigest()
            rows.append((category, question["question"], digest, json.dumps(question["options"], ensure_ascii=False),
                         question["answer"], question["explanation"]))
    conn.executemany(query, rows)


def create_user(name: str, email: str, password: str) -> int:
    clean_name = name.strip()
    clean_email = email.strip().lower()
    if not clean_name or len(clean_name) > 120:
        raise ValueError("Nama harus diisi dan maksimal 120 karakter.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", clean_email) or len(clean_email) > 254:
        raise ValueError("Masukkan alamat email yang valid.")
    if len(password) < 8 or len(password.encode("utf-8")) > 72:
        raise ValueError("Password harus berisi 8–72 karakter.")
    password_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")
    try:
        with connection() as conn:
            cursor = conn.execute(
                "INSERT INTO users (name, email, password_hash, is_demo) VALUES (?, ?, ?, 0)",
                (clean_name, clean_email, password_hash),
            )
            user_id = int(cursor.lastrowid)
            _log_activity(conn, user_id, "account_created", "Akun dibuat")
            return user_id
    except mysql.connector.IntegrityError as exc:
        if exc.errno == 1062:
            raise ValueError("Email tersebut sudah terdaftar.") from exc
        raise


def authenticate_user(email: str, password: str) -> dict[str, Any] | None:
    with connection() as conn:
        result = conn.execute(
            "SELECT id, name, email, password_hash, is_demo FROM users WHERE email = ? AND is_demo = 0",
            (email.strip().lower(),),
        ).fetchone()
    if not result or not result["password_hash"]:
        return None
    try:
        valid = bcrypt.checkpw(password.encode("utf-8"), result["password_hash"].encode("ascii"))
    except (ValueError, TypeError):
        valid = False
    if not valid:
        return None
    return {key: result[key] for key in ("id", "name", "email", "is_demo")}


def get_demo_user_id() -> int:
    with connection() as conn:
        conn.execute(
            "INSERT IGNORE INTO users (name, email, password_hash, is_demo) VALUES (?, ?, NULL, 1)",
            ("Pengunjung Expo", "expo@edumind.local"),
        )
        result = conn.execute("SELECT id FROM users WHERE email = ? AND is_demo = 1", ("expo@edumind.local",)).fetchone()
    if not result:
        raise RuntimeError("Profil demo tidak dapat disiapkan.")
    return int(result["id"])


def _log_activity(conn: DatabaseConnection, user_id: int, activity_type: str, description: str, is_demo: bool = False, at: datetime | None = None) -> None:
    conn.execute(
        "INSERT INTO activity_logs (user_id, activity_type, description, created_at, is_demo) VALUES (?, ?, ?, ?, ?)",
        (user_id, activity_type, description, at or datetime.now(), int(is_demo)),
    )


def list_tasks(status: str | None = None, include_demo: bool = True) -> list[dict[str, Any]]:
    user_id = _owner()
    clauses, params = ["user_id = ?"], [user_id]
    if status and status != "Semua":
        clauses.append("status = ?")
        params.append(status)
    if not include_demo:
        clauses.append("is_demo = 0")
    with connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM tasks WHERE {' AND '.join(clauses)} "
            "ORDER BY status = 'Selesai', due_date IS NULL, due_date, id DESC",
            params,
        ).fetchall()
    return rows


def create_task(title: str, description: str = "", due_date: str | None = None, priority: str = "Sedang", is_demo: bool = False) -> int:
    user_id = _owner()
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Judul tugas tidak boleh kosong.")
    if priority not in {"Rendah", "Sedang", "Tinggi"}:
        raise ValueError("Prioritas tidak valid.")
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO tasks (user_id, title, description, due_date, priority, is_demo) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, clean_title, description.strip(), due_date or None, priority, int(is_demo)),
        )
        task_id = int(cursor.lastrowid)
        _log_activity(conn, user_id, "task_created", f"Tugas dibuat: {clean_title}", is_demo)
        return task_id


def update_task(task_id: int, title: str, description: str, due_date: str | None, priority: str, status: str) -> None:
    user_id = _owner()
    if not title.strip():
        raise ValueError("Judul tugas tidak boleh kosong.")
    if priority not in {"Rendah", "Sedang", "Tinggi"} or status not in {"Belum mulai", "Sedang dikerjakan", "Selesai"}:
        raise ValueError("Prioritas atau status tidak valid.")
    with connection() as conn:
        existing = conn.execute("SELECT is_demo FROM tasks WHERE id = ? AND user_id = ?", (task_id, user_id)).fetchone()
        if existing is None:
            raise ValueError("Tugas tidak ditemukan.")
        conn.execute(
            "UPDATE tasks SET title = ?, description = ?, due_date = ?, priority = ?, status = ? WHERE id = ? AND user_id = ?",
            (title.strip(), description.strip(), due_date or None, priority, status, task_id, user_id),
        )
        if status == "Selesai":
            _log_activity(conn, user_id, "task_completed", f"Tugas selesai: {title.strip()}", bool(existing["is_demo"]))


def delete_task(task_id: int) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM tasks WHERE id = ? AND user_id = ?", (task_id, _owner()))


def search_notes(query: str = "") -> list[dict[str, Any]]:
    pattern, user_id = f"%{query.strip()}%", _owner()
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM notes WHERE user_id = ? AND (title LIKE ? OR content LIKE ?) ORDER BY updated_at DESC, id DESC",
            (user_id, pattern, pattern),
        ).fetchall()


def save_note(title: str, content: str, note_id: int | None = None, source_name: str | None = None, is_demo: bool = False, category: str = "Umum") -> int:
    user_id = _owner()
    if not title.strip():
        raise ValueError("Judul catatan tidak boleh kosong.")
    with connection() as conn:
        effective_demo = int(is_demo)
        if note_id is None:
            cursor = conn.execute(
                "INSERT INTO notes (user_id, title, content, category, source_name, is_demo) VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, title.strip(), content.strip(), category, source_name, int(is_demo)),
            )
            note_id = int(cursor.lastrowid)
        else:
            existing = conn.execute("SELECT is_demo FROM notes WHERE id = ? AND user_id = ?", (note_id, user_id)).fetchone()
            if existing is None:
                raise ValueError("Catatan tidak ditemukan.")
            effective_demo = int(existing["is_demo"])
            conn.execute(
                "UPDATE notes SET title = ?, content = ?, source_name = ?, category = ? WHERE id = ? AND user_id = ?",
                (title.strip(), content.strip(), source_name, category, note_id, user_id),
            )
        _log_activity(conn, user_id, "note_saved", f"Catatan disimpan: {title.strip()}", bool(effective_demo))
        return note_id


def delete_note(note_id: int) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM notes WHERE id = ? AND user_id = ?", (note_id, _owner()))


def list_quiz_questions(category: str | None = None) -> list[dict[str, Any]]:
    with connection() as conn:
        if category:
            rows = conn.execute("SELECT * FROM quiz_questions WHERE category = ? ORDER BY id", (category,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM quiz_questions ORDER BY category, id").fetchall()
    for row in rows:
        row["options"] = json.loads(row.pop("options_json"))
        row["answer"] = row.pop("correct_index")
    return rows


def save_quiz_attempt(category: str, score: int, total: int, answers: list[dict[str, Any]], is_demo: bool = False) -> int:
    user_id = _owner()
    if total < 1 or not 0 <= score <= total:
        raise ValueError("Skor kuis tidak valid.")
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO quizzes (user_id, category, score, total, is_demo) VALUES (?, ?, ?, ?, ?)",
            (user_id, category, score, total, int(is_demo)),
        )
        quiz_id = int(cursor.lastrowid)
        for item in answers:
            attempt = conn.execute(
                "INSERT INTO quiz_attempts (user_id, quiz_id, question_index, selected_index, correct_index) VALUES (?, ?, ?, ?, ?)",
                (user_id, quiz_id, int(item["question_index"]), item.get("selected_index"), int(item["correct_index"])),
            )
            question = conn.execute(
                "SELECT id FROM quiz_questions WHERE category = ? ORDER BY id LIMIT 1 OFFSET ?",
                (category, int(item["question_index"])),
            ).fetchone()
            conn.execute(
                "INSERT INTO quiz_answers (attempt_id, question_id, selected_index, is_correct) VALUES (?, ?, ?, ?)",
                (attempt.lastrowid, question["id"] if question else None, item.get("selected_index"),
                 int(item.get("selected_index") == item["correct_index"])),
            )
        _log_activity(conn, user_id, "quiz_completed", f"Kuis {category}: {score}/{total}", is_demo)
        return quiz_id


def list_quiz_attempts(limit: int = 50) -> list[dict[str, Any]]:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM quizzes WHERE user_id = ? ORDER BY completed_at DESC, id DESC LIMIT ?",
            (_owner(), limit),
        ).fetchall()


def save_study_session(subject: str, duration_minutes: int, started_at: datetime, completed_at: datetime, session_type: str = "Fokus", is_demo: bool = False) -> int:
    user_id = _owner()
    if duration_minutes < 1:
        raise ValueError("Durasi sesi harus lebih dari nol.")
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO study_sessions (user_id, subject, duration_minutes, session_type, started_at, completed_at, is_demo) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, subject.strip() or "Belajar mandiri", duration_minutes, session_type, started_at, completed_at, int(is_demo)),
        )
        _log_activity(conn, user_id, "study_session", f"Sesi fokus {duration_minutes} menit", is_demo, completed_at)
        return int(cursor.lastrowid)


def list_study_sessions(limit: int = 500) -> list[dict[str, Any]]:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM study_sessions WHERE user_id = ? ORDER BY completed_at DESC LIMIT ?",
            (_owner(), limit),
        ).fetchall()


def save_chat_message(role: str, content: str, is_demo: bool = False) -> int:
    user_id = _owner()
    if role not in {"user", "assistant"} or not content.strip():
        raise ValueError("Pesan chat tidak valid.")
    with connection() as conn:
        cursor = conn.execute(
            "INSERT INTO chat_messages (user_id, role, content, is_demo) VALUES (?, ?, ?, ?)",
            (user_id, role, content.strip(), int(is_demo)),
        )
        return int(cursor.lastrowid)


def list_chat_messages(limit: int = 100) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM (SELECT * FROM chat_messages WHERE user_id = ? ORDER BY id DESC LIMIT ?) recent ORDER BY id",
            (_owner(), limit),
        ).fetchall()
    return rows


def clear_chat_history() -> None:
    with connection() as conn:
        conn.execute("DELETE FROM chat_messages WHERE user_id = ?", (_owner(),))


def get_dashboard_data() -> dict[str, Any]:
    user_id = _owner()
    with connection() as conn:
        task_rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM tasks WHERE user_id = ? GROUP BY status", (user_id,)
        ).fetchall()
        session_rows = conn.execute(
            "SELECT DATE(completed_at) AS day, SUM(duration_minutes) AS minutes FROM study_sessions "
            "WHERE user_id = ? GROUP BY DATE(completed_at) ORDER BY day", (user_id,)
        ).fetchall()
        subject_rows = conn.execute(
            "SELECT subject, COUNT(*) AS sessions, SUM(duration_minutes) AS minutes, MAX(completed_at) AS last_studied "
            "FROM study_sessions WHERE user_id = ? GROUP BY subject "
            "ORDER BY minutes DESC, last_studied DESC",
            (user_id,),
        ).fetchall()
        quiz_rows = conn.execute(
            "SELECT category, score, total, completed_at FROM quizzes WHERE user_id = ? ORDER BY completed_at",
            (user_id,),
        ).fetchall()
        activity_rows = conn.execute(
            "SELECT DATE(created_at) AS day FROM activity_logs WHERE user_id = ? "
            "UNION SELECT DATE(completed_at) FROM study_sessions WHERE user_id = ?", (user_id, user_id)
        ).fetchall()
        session_count = conn.execute("SELECT COUNT(*) AS n FROM study_sessions WHERE user_id = ?", (user_id,)).fetchone()["n"]
    tasks = {row["status"]: int(row["n"]) for row in task_rows}
    activity_dates = {row["day"] if isinstance(row["day"], date) else date.fromisoformat(str(row["day"])) for row in activity_rows if row["day"]}
    streak = 0
    day = date.today()
    if day not in activity_dates:
        day -= timedelta(days=1)
    while day in activity_dates:
        streak += 1
        day -= timedelta(days=1)
    valid_quizzes = [row for row in quiz_rows if row["total"]]
    quiz_average = sum((row["score"] / row["total"]) * 100 for row in valid_quizzes) / len(valid_quizzes) if valid_quizzes else 0.0
    return {
        "tasks": tasks,
        "study_minutes": sum(int(row["minutes"] or 0) for row in session_rows),
        "quiz_average": quiz_average,
        "streak": streak,
        "sessions": int(session_count),
        "activity": [{"date": str(row["day"])[:10], "minutes": int(row["minutes"] or 0)} for row in session_rows],
        "subjects": [
            {
                "subject": str(row["subject"] or "Belajar mandiri"),
                "sessions": int(row["sessions"]),
                "minutes": int(row["minutes"] or 0),
                "last_studied": row["last_studied"],
            }
            for row in subject_rows
        ],
        "quiz_history": [
            {
                "category": str(row["category"]),
                "completed_at": row["completed_at"],
                "score_pct": row["score"] / row["total"] * 100,
            }
            for row in valid_quizzes
        ],
    }


def seed_demo_data() -> None:
    user_id = _owner()
    with connection() as conn:
        _require_demo_owner(conn, user_id)
        seeded = conn.execute(
            "SELECT 1 FROM activity_logs WHERE user_id = ? AND activity_type = 'demo_seed' LIMIT 1", (user_id,)
        ).fetchone()
        if seeded:
            return
        today = date.today()
        tasks = [
            ("Rangkum materi Machine Learning", "Buat ringkasan supervised learning.", today + timedelta(days=2), "Tinggi", "Belum mulai"),
            ("Latihan statistika dasar", "Kerjakan latihan distribusi probabilitas.", today + timedelta(days=1), "Sedang", "Sedang dikerjakan"),
            ("Baca bab basis data", "Bab normalisasi dan relasi.", today - timedelta(days=1), "Rendah", "Selesai"),
        ]
        conn.executemany(
            "INSERT INTO tasks (user_id, title, description, due_date, priority, status, is_demo) VALUES (?, ?, ?, ?, ?, ?, 1)",
            [(user_id, *task) for task in tasks],
        )
        conn.execute(
            "INSERT INTO notes (user_id, title, content, source_name, is_demo) VALUES (?, ?, ?, ?, 1)",
            (user_id, "Pengantar Machine Learning", "Machine learning mempelajari pola dari data. Supervised learning menggunakan label, sedangkan unsupervised learning menemukan struktur tanpa label. Evaluasi model membantu mengukur generalisasi.", "Catatan demo"),
        )
        for days_ago, minutes in [(6, 25), (5, 50), (3, 25), (2, 50), (0, 25)]:
            end = datetime.combine(today - timedelta(days=days_ago), datetime.min.time()).replace(hour=15)
            conn.execute(
                "INSERT INTO study_sessions (user_id, subject, duration_minutes, session_type, started_at, completed_at, is_demo) VALUES (?, ?, ?, ?, ?, ?, 1)",
                (user_id, "Belajar demo", minutes, "Fokus", end - timedelta(minutes=minutes), end),
            )
            _log_activity(conn, user_id, "study_session", f"Sesi demo {minutes} menit", True, end)
        conn.execute(
            "INSERT INTO quizzes (user_id, category, score, total, is_demo) VALUES (?, ?, ?, ?, 1)",
            (user_id, "Python", 4, 5),
        )
        _log_activity(conn, user_id, "demo_seed", "Data demo EduMind diaktifkan", is_demo=True)


def reset_demo_data() -> None:
    user_id = _owner()
    with connection() as conn:
        _require_demo_owner(conn, user_id)
        conn.execute("DELETE FROM quiz_answers WHERE attempt_id IN (SELECT id FROM quiz_attempts WHERE user_id = ? AND quiz_id IN (SELECT id FROM quizzes WHERE user_id = ? AND is_demo = 1))", (user_id, user_id))
        conn.execute("DELETE FROM quiz_attempts WHERE user_id = ? AND quiz_id IN (SELECT id FROM quizzes WHERE user_id = ? AND is_demo = 1)", (user_id, user_id))
        for table in ("tasks", "notes", "quizzes", "study_sessions", "chat_messages", "activity_logs"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ? AND is_demo = 1", (user_id,))
