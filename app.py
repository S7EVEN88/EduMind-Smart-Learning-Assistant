from __future__ import annotations

import base64
import json
import time
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from database import db
from services import ai_service, pdf_service
from services.quiz_service import score_answers

ROOT = Path(__file__).resolve().parent
LEGACY_DEMO_REPLY_PREFIX = "**Mode demo — jawaban ini simulasi, bukan respons Gemini.**"
st.set_page_config(page_title="EduMind — Learn Smarter", page_icon="🧠", layout="wide", initial_sidebar_state="expanded")

LOGO_DATA_URI = (
    "data:image/png;base64,"
    + base64.b64encode((ROOT / "assets" / "edumind-logo.png").read_bytes()).decode("ascii")
)


def show_database_setup(error: str) -> None:
    st.title("EduMind · Perlu menyiapkan MariaDB")
    st.error(error)
    st.markdown(
        "1. Nyalakan **MySQL** pada XAMPP Control Panel.\n"
        "2. Buka phpMyAdmin (`http://localhost/phpmyadmin`) dan buat database **edumind_db**.\n"
        "3. Pilih database tersebut, lalu impor `database/edumind_db.sql`.\n"
        "4. Salin `.env.example` menjadi `.env`, lalu isi kredensial MySQL sesuai README.\n"
        "5. Muat ulang halaman ini."
    )


try:
    db.init_db()
except (RuntimeError, OSError) as exc:
    show_database_setup(str(exc))
    st.stop()


def load_css() -> None:
    css = (ROOT / "assets" / "styles.css").read_text(encoding="utf-8")
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)


def metric(label: str, value: str, caption: str, icon: str) -> None:
    st.markdown(
        f'<div class="metric-card"><div class="metric-label">{icon} &nbsp;{label}</div>'
        f'<div class="metric-value">{value}</div><div class="metric-caption">{caption}</div></div>',
        unsafe_allow_html=True,
    )


def page_header(title: str, subtitle: str) -> None:
    st.title(title)
    st.caption(subtitle)


def sidebar() -> str:
    with st.sidebar:
        with st.container(key="app-sidebar"):
            st.markdown(
                f'<div class="sidebar-brand"><img class="brand-mark" src="{LOGO_DATA_URI}" alt="Logo EduMind"></div>',
                unsafe_allow_html=True,
            )
            nav_groups = [
                ("utama", "UTAMA", [
                    ("Dashboard", "🏠"),
                    ("AI Assistant", "💬"),
                    ("Smart Notes", "📝"),
                    ("Kuis Interaktif", "🧩"),
                ]),
                ("belajar", "BELAJAR", [
                    ("Study Planner", "📅"),
                    ("Pomodoro", "⏱"),
                    ("Learning Analytics", "📊"),
                ]),
            ]
            nav_items = [page for _, _, group_items in nav_groups for page, _ in group_items]
            page_names = nav_items
            selected_page = str(st.session_state.get("navigation", "Dashboard"))
            if selected_page not in page_names:
                selected_page = selected_page.split("  ", 1)[-1]
                if selected_page not in page_names:
                    selected_page = "Dashboard"
                st.session_state.navigation = selected_page
            with st.container(key="sidebar-navigation"):
                index = 0
                for group_key, group_label, group_items in nav_groups:
                    with st.container(key=f"sidebar-group-{group_key}"):
                        st.markdown(
                            f'<div class="sidebar-section-label">{group_label}</div>',
                            unsafe_allow_html=True,
                        )
                        for nav_item, icon in group_items:
                            if st.button(
                                nav_item,
                                key=f"sidebar_nav_{index}",
                                type="primary" if selected_page == nav_item else "secondary",
                                icon=icon,
                                use_container_width=True,
                            ):
                                st.session_state.navigation = nav_item
                                st.rerun()
                            index += 1
            page = str(st.session_state.get("navigation", "Dashboard"))
            user = st.session_state["user"]
            user_name = escape(str(user["name"]))
            user_email = escape(str(user["email"]))
            initials = "".join(part[0].upper() for part in str(user["name"]).split()[:2]) or "E"
            if user["is_demo"]:
                with st.expander("Kelola data demo"):
                    st.caption("Data contoh terpisah dari data akun pribadi.")
                    if st.button("Isi ulang data contoh", use_container_width=True, key="refill_demo_data"):
                        db.seed_demo_data()
                        st.session_state.show_tour = True
                        st.rerun()
                    if st.button("Reset data demo", use_container_width=True):
                        st.session_state.confirm_demo_reset = True
                    if st.session_state.get("confirm_demo_reset"):
                        st.warning("Hapus semua data demo?")
                        confirm_col, cancel_col = st.columns(2)
                        if confirm_col.button("Ya, hapus", key="confirm_reset"):
                            db.reset_demo_data()
                            st.session_state.confirm_demo_reset = False
                            st.success("Data demo dihapus.")
                            st.rerun()
                        if cancel_col.button("Batal", key="cancel_reset"):
                            st.session_state.confirm_demo_reset = False
                            st.rerun()
            with st.container(key="sidebar-bottom"):
                profile_col, logout_col = st.columns([1, 0.18], gap="small", vertical_alignment="center")
                with profile_col:
                    st.markdown(
                        '<div class="sidebar-profile">'
                        f'<span class="sidebar-avatar">{escape(initials)}</span>'
                        '<div class="sidebar-profile-text">'
                        f'<strong>{user_name}</strong><span>{user_email}</span></div></div>',
                        unsafe_allow_html=True,
                    )
                with logout_col:
                    logout_clicked = st.button(
                        "Keluar",
                        icon=":material/logout:",
                        help="Keluar dari akun",
                        type="secondary",
                        key="sidebar_logout",
                        use_container_width=True,
                    )
                if logout_clicked:
                    st.session_state.clear()
                    db.clear_current_user()
                    st.rerun()
    return page


def _pomodoro_state() -> dict:
    if "pomodoro" not in st.session_state:
        st.session_state.pomodoro = {
            "running": False, "mode": "Fokus", "duration": 25, "subject": "",
            "ends_at": None, "started_at": None, "saved": False,
            "completion_notice": None, "paused_remaining": 0,
        }
    return st.session_state.pomodoro


def _dashboard_session_panel(tasks: list[dict]) -> None:
    timer = _pomodoro_state()
    with st.container(key="dashboard-session-card"):
        st.markdown('<div class="dashboard-card-heading"><h3>Sesi belajar</h3></div>', unsafe_allow_html=True)
        task_subjects = [str(task["title"]) for task in tasks if task["status"] != "Selesai"]
        subjects = list(dict.fromkeys(["Belajar mandiri", *task_subjects]))
        duration_labels = {"25 menit": 25, "50 menit": 50}
        subject_col, duration_col = st.columns(2, gap="small")
        with subject_col:
            st.selectbox("Mata kuliah / fokus", subjects, key="dashboard_focus_subject", disabled=timer["running"])
        with duration_col:
            selected_duration = st.selectbox(
                "Durasi",
                list(duration_labels),
                index=1 if timer["duration"] == 50 else 0,
                key="dashboard_focus_duration",
                disabled=timer["running"],
            )
        duration = int(timer["duration"]) if timer["running"] or timer.get("paused_remaining") else duration_labels[selected_duration]

        if timer.get("completion_notice"):
            st.success(timer["completion_notice"])

        if timer["running"]:
            @st.fragment(run_every="1s")
            def dashboard_timer_display() -> None:
                remaining = max(0, int(timer["ends_at"] - time.time()))
                minutes, seconds = divmod(remaining, 60)
                progress = 1 - remaining / max(1, duration * 60)
                circumference = 565
                dash = circumference * progress
                st.markdown(
                    f'<div class="dashboard-timer-ring">'
                    f'<svg viewBox="0 0 200 200" aria-hidden="true">'
                    f'<circle class="timer-track" cx="100" cy="100" r="90"></circle>'
                    f'<circle class="timer-progress" cx="100" cy="100" r="90" '
                    f'style="stroke-dasharray:{circumference};stroke-dashoffset:{circumference-dash}"></circle>'
                    f'</svg><div class="dashboard-timer-content"><strong>{minutes:02d}:{seconds:02d}</strong>'
                    f'<span>Sedang fokus</span></div></div>',
                    unsafe_allow_html=True,
                )
                if remaining == 0 and not timer["saved"]:
                    completed = datetime.now()
                    if timer["mode"] == "Fokus":
                        db.save_study_session(
                            timer["subject"] or "Belajar mandiri",
                            timer["duration"],
                            datetime.fromtimestamp(timer["started_at"]),
                            completed,
                        )
                        timer["completion_notice"] = "Sesi fokus selesai dan tersimpan. Bagus, pertahankan ritmenya!"
                    else:
                        timer["completion_notice"] = "Waktu istirahat selesai. Siap fokus kembali?"
                    timer["saved"] = True
                    timer["running"] = False
                    st.rerun()
            dashboard_timer_display()
        else:
            remaining = int(timer.get("paused_remaining") or (duration * 60))
            minutes, seconds = divmod(remaining, 60)
            progress = 1 - remaining / max(1, duration * 60)
            if not timer.get("paused_remaining") and not timer["saved"]:
                progress = 0.25
            elif timer["saved"]:
                progress = 1.0
            circumference = 565
            dash = circumference * progress
            st.markdown(
                f'<div class="dashboard-timer-ring">'
                f'<svg viewBox="0 0 200 200" aria-hidden="true">'
                f'<circle class="timer-track" cx="100" cy="100" r="90"></circle>'
                f'<circle class="timer-progress" cx="100" cy="100" r="90" '
                f'style="stroke-dasharray:{circumference};stroke-dashoffset:{circumference-dash}"></circle>'
                f'</svg><div class="dashboard-timer-content"><strong>{minutes:02d}:{seconds:02d}</strong>'
                f'<span>{"Sesi selesai" if timer["saved"] else "Sesi dijeda" if timer.get("paused_remaining") else "Siap fokus"}</span></div></div>',
                unsafe_allow_html=True,
            )

        start_col, pause_col = st.columns(2)
        if timer["running"]:
            if pause_col.button("Jeda", use_container_width=True, key="dashboard_pause"):
                timer["running"] = False
                timer["paused_remaining"] = max(0, int(timer["ends_at"] - time.time()))
                st.rerun()
        elif timer.get("saved"):
            if start_col.button("Mulai sesi baru", type="primary", use_container_width=True, key="dashboard_next_session"):
                timer.update(
                    running=False, mode="Fokus", duration=duration_labels[selected_duration],
                    ends_at=None, started_at=None, saved=False, completion_notice=None,
                    paused_remaining=0,
                )
                st.rerun()
        else:
            label = "Lanjutkan" if timer.get("paused_remaining") else "Mulai fokus"
            if start_col.button(label, type="primary", use_container_width=True, key="dashboard_start"):
                timer["mode"] = "Fokus"
                timer["duration"] = duration
                timer["subject"] = st.session_state.get("dashboard_focus_subject", "Belajar mandiri")
                remaining = int(timer.get("paused_remaining") or 0)
                timer["started_at"] = time.time() - (duration * 60 - remaining)
                timer["ends_at"] = time.time() + (remaining or duration * 60)
                timer["running"] = True
                timer["saved"] = False
                timer["completion_notice"] = None
                timer["paused_remaining"] = 0
                st.rerun()
        if pause_col.button("Reset", use_container_width=True, key="dashboard_reset"):
            timer.update(
                running=False, mode="Fokus", duration=duration_labels[selected_duration],
                ends_at=None, started_at=None, saved=False, completion_notice=None,
                paused_remaining=0,
            )
            st.rerun()


def _dashboard_recommendation(tasks: list[dict], data: dict, sessions: list[dict]) -> tuple[str, str, str]:
    latest_task = tasks[0] if tasks else None
    category_scores: dict[str, list[float]] = {}
    for attempt in data["quiz_history"]:
        category = str(attempt.get("category") or "Kuis")
        category_scores.setdefault(category, []).append(float(attempt["score_pct"]))
    weakest_category = min(
        (
            (category, sum(scores) / len(scores))
            for category, scores in category_scores.items()
        ),
        key=lambda item: item[1],
        default=None,
    )
    latest_session = sessions[0] if sessions else None

    details: list[str] = []
    target, action = "Study Planner", "Buka Study Planner"
    if latest_task:
        title = escape(str(latest_task["title"]))
        due_date = latest_task["due_date"]
        due_text = ""
        if due_date:
            parsed_due = due_date if isinstance(due_date, date) else date.fromisoformat(str(due_date)[:10])
            days_left = (parsed_due - date.today()).days
            due_text = (
                " Tenggatnya sudah lewat."
                if days_left < 0
                else " Tenggatnya hari ini."
                if days_left == 0
                else f" Tenggat dalam {days_left} hari."
            )
        details.append(
            f"Prioritaskan <strong>{title}</strong> ({escape(str(latest_task['priority']).lower())})."
            f"{due_text}"
        )
    if weakest_category:
        category, average = weakest_category
        details.append(
            f"Latih kembali <strong>{escape(category)}</strong>; rata-rata nilaimu "
            f"{average:.0f}%."
        )
        if latest_task is None:
            target, action = "Kuis Interaktif", "Latihan kuis"
    if latest_session:
        details.append(
            f"Sesi terakhir membahas <strong>{escape(str(latest_session['subject']))}</strong> "
            f"selama {int(latest_session['duration_minutes'])} menit."
        )
        if latest_task is None and weakest_category is None:
            target, action = "Pomodoro", "Lanjutkan belajar"
    if details:
        details.append("Pilih satu langkah kecil dan mulai dengan fokus 25 menit.")
        return " ".join(details), target, action
    return (
        "Mulai dengan satu target sederhana atau sesi fokus singkat. "
        "Aktivitasmu akan membantu EduMind memberi saran yang lebih relevan.",
        "Study Planner",
        "Tambah tugas",
    )


def _navigate_dashboard(target: str, focus_subject: str | None = None) -> None:
    if focus_subject:
        _pomodoro_state()["subject"] = focus_subject
    st.session_state.navigation = target
    st.rerun()


def _dashboard_week_chart(data: dict) -> None:
    today = date.today()
    week_dates = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    date_keys = [day.isoformat() for day in week_dates]
    study_minutes = {day: 0 for day in date_keys}
    quiz_counts = {day: 0 for day in date_keys}
    quiz_scores: dict[str, list[float]] = {day: [] for day in date_keys}

    for activity in data["activity"]:
        day = str(activity["date"])[:10]
        if day in study_minutes:
            study_minutes[day] += int(activity["minutes"])
    for attempt in data["quiz_history"]:
        day = str(attempt["completed_at"])[:10]
        if day in quiz_counts:
            quiz_counts[day] += 1
            quiz_scores[day].append(float(attempt["score_pct"]))

    has_activity = any(study_minutes.values()) or any(quiz_counts.values())
    with st.container(key="dashboard-weekly-chart"):
        st.markdown(
            '<div class="dashboard-card-heading"><h3>Progres minggu ini</h3></div>',
            unsafe_allow_html=True,
        )
        if not has_activity:
            st.markdown(
                '<p class="dashboard-week-empty">Belum ada aktivitas. Grafik terisi setelah sesi pertama.</p>',
                unsafe_allow_html=True,
            )
        values = [study_minutes[day] + quiz_counts[day] * 25 for day in date_keys]
        max_value = max(values) if values else 0
        day_labels = ("Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min")
        bars = []
        for index, value in enumerate(values):
            height = max(8, round(value / max_value * 82)) if max_value else 8
            today_class = " is-today" if index == 6 else ""
            bars.append(
                f'<div class="week-bar-item"><span class="week-bar-track">'
                f'<span class="week-bar-fill{today_class}" style="height:{height}px"></span>'
                f'</span><small>{day_labels[index]}</small></div>'
            )
        st.markdown(f'<div class="dashboard-week-bars">{"".join(bars)}</div>', unsafe_allow_html=True)


def dashboard() -> None:
    data = db.get_dashboard_data()
    all_tasks = db.list_tasks()
    recent_sessions = db.list_study_sessions(limit=3)
    recent_subjects = sorted(
        data.get("subjects", []),
        key=lambda subject: str(subject.get("last_studied") or ""),
        reverse=True,
    )[:3]
    if not recent_subjects and recent_sessions:
        seen_subjects: set[str] = set()
        for session in recent_sessions:
            subject_name = str(session["subject"] or "Belajar mandiri")
            if subject_name in seen_subjects:
                continue
            seen_subjects.add(subject_name)
            recent_subjects.append(
                {
                    "subject": subject_name,
                    "last_studied": session["completed_at"],
                    "minutes": int(session["duration_minutes"]),
                }
            )
    today = date.today()
    hour = datetime.now().hour
    greeting = "Selamat pagi" if hour < 11 else "Selamat siang" if hour < 15 else "Selamat sore" if hour < 19 else "Selamat malam"
    first_name = escape(str(st.session_state["user"]["name"]).split()[0])
    weekday_names = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
    month_names = ("Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober", "November", "Desember")
    st.markdown(
        f'<div class="dashboard-page-heading"><h1>{greeting}, {first_name}</h1>'
        f'<div class="dashboard-heading-meta"><p>Konsistensi kecil hari ini membangun pencapaian besar.</p>'
        f'<div class="dashboard-date">{weekday_names[today.weekday()]}, {today.day} {month_names[today.month - 1]} {today.year}</div></div></div>',
        unsafe_allow_html=True,
    )

    priority_order = {"Tinggi": 0, "Sedang": 1, "Rendah": 2}
    active_tasks = [task for task in all_tasks if task["status"] != "Selesai"]

    def task_sort_key(task: dict) -> tuple:
        due_date = task["due_date"]
        due_value = date.fromisoformat(str(due_date)[:10]) if due_date else date.max
        return (due_value, priority_order.get(str(task["priority"]), 3), int(task["id"]))

    priority_tasks = sorted(active_tasks, key=task_sort_key)[:3]
    active_quiz_history = data["quiz_history"][-5:]
    recommendation, recommendation_target, recommendation_action = _dashboard_recommendation(
        priority_tasks, data, recent_sessions
    )
    has_ai_recommendation = bool(
        ai_service.is_configured()
        and st.session_state.get("dashboard_recommendation_ai")
    )
    if has_ai_recommendation:
        recommendation = str(st.session_state.dashboard_recommendation_ai)

    completed_tasks = int(data["tasks"].get("Selesai", 0))
    total_tasks = sum(int(count) for count in data["tasks"].values())
    stats = [
        ("Waktu belajar", f"{data['study_minutes'] // 60}j {data['study_minutes'] % 60}m", "Total tercatat"),
        ("Tugas selesai", str(completed_tasks), f"dari {total_tasks} tugas"),
        ("Rata-rata kuis", f"{data['quiz_average']:.0f}%" if data["quiz_history"] else "—", "Nilai tersimpan"),
        ("Learning streak", f"{data['streak']} hari", "Berdasarkan aktivitas"),
    ]
    with st.container(key="dashboard-stat-grid"):
        stat_cols = st.columns(4, gap="small")
        for index, (column, (label, value, caption)) in enumerate(zip(stat_cols, stats)):
            with column:
                st.markdown(
                    f'<div class="dashboard-stat-card stat-accent-{index + 1}"><span class="dashboard-stat-accent"></span>'
                    f'<span class="dashboard-stat-label">{escape(label)}</span>'
                    f'<strong>{escape(value)}</strong><small>{escape(caption)}</small></div>',
                    unsafe_allow_html=True,
                )

    main_col, side_col = st.columns([1.85, 1], gap="large")

    with main_col:
        with st.container(key="reco_card"):
            st.markdown(
                '<div class="recommendation-eyebrow">REKOMENDASI BELAJAR</div>'
                '<h3 class="recommendation-title">Mulai dari satu langkah kecil</h3>',
                unsafe_allow_html=True,
            )
            st.markdown(
                f'<p class="recommendation-description">{escape(recommendation) if has_ai_recommendation else recommendation}</p>',
                unsafe_allow_html=True,
            )
            action_col, focus_col = st.columns(2, gap="small")
            if action_col.button("Tambah tugas", type="primary", use_container_width=True, key="dashboard_reco_add_task"):
                _navigate_dashboard("Study Planner")
            if focus_col.button("Mulai sesi fokus", use_container_width=True, key="dashboard_reco_start_focus"):
                _navigate_dashboard("Pomodoro")
            if recommendation_action != "Tambah tugas" and st.button(
                recommendation_action,
                key="dashboard_recommendation_action",
            ):
                _navigate_dashboard(recommendation_target)
            if ai_service.is_configured() and st.button(
                "Personalisasi dengan Gemini",
                key="dashboard_generate_recommendation",
            ):
                task_context = "; ".join(
                    f"{task['title']} (prioritas {task['priority']}, status {task['status']}, deadline {task['due_date'] or 'tidak ada'})"
                    for task in priority_tasks
                ) or "Tidak ada tugas aktif."
                quiz_context = "; ".join(
                    f"{attempt.get('category') or 'Kuis'}: {attempt['score_pct']:.0f}%"
                    for attempt in active_quiz_history
                ) or "Belum ada hasil kuis."
                session_context = "; ".join(
                    f"{session['subject']}: {session['duration_minutes']} menit"
                    for session in recent_sessions
                ) or "Belum ada sesi belajar."
                prompt = (
                    "Buat satu rekomendasi belajar yang spesifik dan singkat dalam bahasa Indonesia "
                    "berdasarkan data berikut. Berikan langkah yang dapat dilakukan sekarang dan arahkan "
                    "ke tugas, latihan kuis, atau sesi fokus yang relevan. Jangan mengarang data.\n"
                    f"Tugas aktif: {task_context}\n"
                    f"Hasil kuis terbaru: {quiz_context}\n"
                    f"Sesi belajar terbaru: {session_context}"
                )
                with st.spinner("Menyiapkan rekomendasi dari Gemini…"):
                    try:
                        st.session_state.dashboard_recommendation_ai = ai_service.ask_assistant(prompt)
                        st.rerun()
                    except (RuntimeError, ValueError) as exc:
                        st.error(str(exc))

        with st.container(key="dashboard-priority-card"):
            heading_col, link_col = st.columns([1, 0.3])
            with heading_col:
                st.markdown('<div class="dashboard-card-heading">'
                            '<h3>Tugas prioritas</h3></div>', unsafe_allow_html=True)
            with link_col:
                if st.button("Lihat semua ↗", key="dashboard_view_tasks"):
                    _navigate_dashboard("Study Planner")
            if priority_tasks:
                for task in priority_tasks:
                    due_date = task["due_date"]
                    if due_date:
                        parsed_due = due_date if isinstance(due_date, date) else date.fromisoformat(str(due_date)[:10])
                        days_left = (parsed_due - today).days
                        due_label = (
                            "Terlambat" if days_left < 0
                            else "Hari ini" if days_left == 0
                            else "Besok" if days_left == 1
                            else f"{parsed_due.day:02d} {month_names[parsed_due.month - 1][:3]}"
                        )
                        due_class = "overdue" if days_left < 0 else "urgent" if days_left <= 1 else "normal"
                    else:
                        due_label, due_class = "Tanpa tenggat", "normal"
                    priority = str(task["priority"])
                    task_progress = 50 if task["status"] == "Sedang dikerjakan" else 0
                    st.markdown(
                        f'<div class="dashboard-task-row"><div class="dashboard-task-main">'
                        f'<span class="dashboard-task-check"></span><div class="dashboard-task-content">'
                        f'<strong>{escape(str(task["title"]))}</strong><span>{escape(str(task["status"]))}</span></div>'
                        f'<div class="dashboard-task-meta"><span class="priority-badge {priority.lower()}">{escape(priority)}</span>'
                        f'<span class="dashboard-task-due {due_class}">{due_label}</span></div></div>'
                        f'<div class="dashboard-task-progress-label"><span>Progress</span><strong>{task_progress}%</strong></div>'
                        f'<div class="dashboard-task-progress"><span style="width:{task_progress}%"></span></div></div>',
                        unsafe_allow_html=True,
                    )
            else:
                st.markdown(
                    '<div class="dashboard-empty-task"><span class="empty-check">✓</span><div class="empty-task-copy">'
                    '<strong>Semua targetmu sudah rapi</strong>'
                    '<span>Tambahkan tugas baru di Study Planner saat ada target belajar berikutnya.</span></div></div>',
                    unsafe_allow_html=True,
                )
                if st.button("Tambah tugas", type="primary", key="dashboard_add_task"):
                    _navigate_dashboard("Study Planner")

    with side_col:
        _dashboard_session_panel(all_tasks)
        _dashboard_week_chart(data)


def _assistant_chat_history() -> list[dict]:
    user_id = int(st.session_state.user["id"])
    if st.session_state.get("assistant_chat_user_id") != user_id:
        st.session_state.assistant_chat_user_id = user_id
        st.session_state.assistant_chat_history = db.list_chat_messages()
    return st.session_state.assistant_chat_history


def _render_user_chat_message(content: str) -> None:
    safe_content = escape(content).replace("\n", "<br>")
    st.markdown(
        f'<div class="ai-user-message-row"><div class="ai-user-bubble">{safe_content}</div></div>',
        unsafe_allow_html=True,
    )


def _render_assistant_chat_message(message: dict, index: int, source_question: str) -> None:
    message_id = str(message.get("id", index))
    content = str(message["content"])
    with st.container(key=f"ai_assistant_message_{message_id}"):
        avatar_col, body_col = st.columns([1, 15], gap="small")
        with avatar_col:
            st.markdown('<div class="ai-assistant-avatar">e</div>', unsafe_allow_html=True)
        with body_col:
            with st.container(key=f"ai_assistant_bubble_{message_id}"):
                st.markdown(content)
            with st.container(key=f"ai_assistant_actions_{message_id}"):
                note_col, quiz_col = st.columns(2, gap="small")
                if note_col.button(
                    "Simpan ke Smart Notes",
                    key=f"ai_save_note_{message_id}",
                ):
                    title_context = " ".join(source_question.split())[:120]
                    note_title = f"Jawaban AI — {title_context}" if title_context else "Jawaban AI EduMind"
                    db.save_note(
                        note_title,
                        content,
                        source_name="AI Study Assistant",
                        category="Artificial Intelligence",
                    )
                    st.success("Jawaban tersimpan di Smart Notes.")
                if quiz_col.button(
                    "Buat kuis dari jawaban ini",
                    key=f"ai_make_quiz_{message_id}",
                ):
                    st.session_state.quiz_source_material = content
                    st.session_state.quiz_source_title = source_question[:120]
                    st.session_state.navigation = "Kuis Interaktif"
                    st.rerun()


def study_assistant() -> None:
    configured = ai_service.is_configured()
    invalid_key = configured and st.session_state.get("gemini_key_invalid", False)
    chat_ready = configured and not invalid_key
    with st.container(key="ai-assistant-header"):
        title_col, actions_col = st.columns([1.35, 1], gap="large")
        with title_col:
            st.markdown(
                '<div class="ai-assistant-heading"><h1>AI Study Assistant</h1>'
                '<p>Teman belajar yang membantu memahami materi dengan lebih terarah.</p></div>',
                unsafe_allow_html=True,
            )
        with actions_col:
            badge_col, new_chat_col = st.columns([1, 1.65], gap="small")
            with badge_col:
                if not configured:
                    badge_text, badge_class = "AI belum aktif", "ai-status-inactive"
                elif invalid_key:
                    badge_text, badge_class = "Kunci tidak valid", "ai-status-error"
                else:
                    badge_text, badge_class = "Gemini aktif", "ai-status-active"
                st.markdown(
                    f'<div class="ai-status-badge {badge_class}">{badge_text}</div>',
                    unsafe_allow_html=True,
                )
            if new_chat_col.button("Percakapan baru", key="ai_new_conversation"):
                db.clear_chat_history()
                st.session_state.assistant_chat_history = []
                st.session_state.assistant_chat_user_id = int(st.session_state.user["id"])
                st.session_state.ai_chat_input = ""
                st.session_state.pop("assistant_chat_error", None)
                st.rerun()

    if not configured or invalid_key:
        if invalid_key:
            st.warning("Gemini menolak API key ini. Masukkan key yang valid untuk melanjutkan.")
        else:
            st.warning("Gemini belum dikonfigurasi. Aktifkan Gemini untuk memakai jawaban AI asli.")
        with st.expander("Aktifkan Gemini AI", expanded=invalid_key):
            st.markdown(
                "Buat atau salin API key dari [Google AI Studio](https://aistudio.google.com/apikey). "
                "Key hanya disimpan sementara di sesi aplikasi ini, tidak di database atau file."
            )
            with st.form("gemini_api_key_form"):
                api_key_input = st.text_input(
                    "Gemini API key",
                    type="password",
                    key="gemini_api_key_input",
                    placeholder="Tempel API key di sini",
                )
                submitted = st.form_submit_button("Aktifkan AI")
            if submitted:
                if not api_key_input.strip():
                    st.error("Masukkan Gemini API key terlebih dahulu.")
                else:
                    st.session_state.gemini_api_key_session = api_key_input.strip()
                    st.session_state.pop("gemini_key_invalid", None)
                    st.rerun()

    request_error = st.session_state.pop("assistant_chat_error", None)
    if request_error:
        st.error(request_error)

    messages = _assistant_chat_history()
    suggestions = [
        ("Jelaskan dengan sederhana", "Jelaskan konsep ini dengan sederhana: "),
        ("Buat ringkasan", "Buat ringkasan materi berikut: "),
        ("Buat 5 soal latihan", "Buat 5 soal latihan tentang: "),
        ("Susun jadwal belajar", "Susun jadwal belajar untuk: "),
    ]
    suggestions_placeholder = st.empty()
    if not messages and chat_ready:
        with suggestions_placeholder.container():
            suggestion_cols = st.columns(4, gap="small")
            for index, (label, prompt) in enumerate(suggestions):
                if suggestion_cols[index].button(label, key=f"ai_suggestion_{index}"):
                    st.session_state.ai_chat_input = prompt
                    st.rerun()

    question = st.chat_input(
        "Tanyakan sesuatu tentang materi belajarmu..." if chat_ready else "Aktifkan Gemini untuk mulai bertanya...",
        key="ai_chat_input",
        max_chars=ai_service.MAX_INPUT_CHARS,
        disabled=not chat_ready,
    )

    with st.container(key="assistant-chat-panel"):
        if not messages and not question:
            empty_message = (
                "Pilih saran di atas atau tulis pertanyaan untuk memulai."
                if chat_ready
                else "Aktifkan Gemini dengan API key untuk memulai percakapan."
            )
            st.markdown(f'<div class="ai-chat-empty">{empty_message}</div>', unsafe_allow_html=True)
        last_user_question = ""
        for index, message in enumerate(messages):
            if message["role"] == "user":
                last_user_question = str(message["content"])
                _render_user_chat_message(last_user_question)
            elif str(message["content"]).startswith(LEGACY_DEMO_REPLY_PREFIX):
                continue
            else:
                _render_assistant_chat_message(message, index, last_user_question)

        if question:
            prompt = question.strip()
            if len(prompt) > ai_service.MAX_INPUT_CHARS:
                st.warning(f"Pertanyaan terlalu panjang. Batasnya {ai_service.MAX_INPUT_CHARS} karakter.")
            elif not prompt:
                st.warning("Tulis pertanyaan sebelum mengirim.")
            elif not chat_ready:
                st.warning("Aktifkan Gemini dengan API key yang valid untuk mengirim pertanyaan.")
            else:
                prior_history = [
                    {"role": str(item["role"]), "content": str(item["content"])}
                    for item in messages
                    if not (
                        item["role"] == "assistant"
                        and str(item["content"]).startswith(
                            LEGACY_DEMO_REPLY_PREFIX
                        )
                    )
                ]
                is_demo = bool(st.session_state.user.get("is_demo"))
                user_message_id = db.save_chat_message("user", prompt, is_demo=is_demo)
                user_message = {
                    "id": user_message_id,
                    "role": "user",
                    "content": prompt,
                    "is_demo": is_demo,
                }
                messages.append(user_message)
                messages = messages[-100:]
                st.session_state.assistant_chat_history = messages
                _render_user_chat_message(prompt)

                with st.container(key=f"ai_assistant_message_{user_message_id}"):
                    avatar_col, body_col = st.columns([1, 15], gap="small")
                    with avatar_col:
                        st.markdown('<div class="ai-assistant-avatar">e</div>', unsafe_allow_html=True)
                    with body_col:
                        with st.container(key=f"ai_assistant_bubble_{user_message_id}"):
                            try:
                                with st.spinner("Menyiapkan jawaban..."):
                                    stream = ai_service.generate_reply(prior_history, prompt)
                                    answer = st.write_stream(stream)
                                if not isinstance(answer, str) or not answer.strip():
                                    raise ai_service.GeminiServiceError(
                                        "Gemini tidak mengembalikan teks. Silakan coba lagi.",
                                        "empty",
                                    )
                                assistant_message_id = db.save_chat_message(
                                    "assistant",
                                    answer,
                                    is_demo=is_demo,
                                )
                                assistant_message = {
                                    "id": assistant_message_id,
                                    "role": "assistant",
                                    "content": answer,
                                    "is_demo": is_demo,
                                }
                                messages.append(assistant_message)
                                messages = messages[-100:]
                                st.session_state.assistant_chat_history = messages
                                st.session_state.pop("gemini_key_invalid", None)
                            except ai_service.GeminiServiceError as exc:
                                if exc.category == "invalid_key":
                                    st.session_state.gemini_key_invalid = True
                                st.session_state.assistant_chat_error = str(exc)
                                st.rerun()

                        with st.container(key=f"ai_assistant_actions_{user_message_id}"):
                            note_col, quiz_col = st.columns(2, gap="small")
                            title_context = " ".join(prompt.split())[:120]
                            if note_col.button(
                                "Simpan ke Smart Notes",
                                key=f"ai_save_note_{user_message_id}",
                            ):
                                db.save_note(
                                    f"Jawaban AI — {title_context}" if title_context else "Jawaban AI EduMind",
                                    answer,
                                    source_name="AI Study Assistant",
                                    category="Artificial Intelligence",
                                )
                                st.success("Jawaban tersimpan di Smart Notes.")
                            if quiz_col.button(
                                "Buat kuis dari jawaban ini",
                                key=f"ai_make_quiz_{user_message_id}",
                            ):
                                st.session_state.quiz_source_material = answer
                                st.session_state.quiz_source_title = prompt[:120]
                                st.session_state.navigation = "Kuis Interaktif"
                                st.rerun()

    st.caption("AI bisa keliru. Periksa kembali informasi penting.")


NOTE_CATEGORIES = ["Umum", "Python", "Database", "Artificial Intelligence", "Materi kuliah"]


def _find_note(note_id: int) -> dict | None:
    return next((note for note in db.search_notes() if int(note["id"]) == note_id), None)


@st.dialog("Catatan baru", width="medium")
def create_note_dialog() -> None:
    with st.form("new_note_dialog_form", clear_on_submit=True):
        title = st.text_input("Judul")
        category = st.selectbox("Mata kuliah", NOTE_CATEGORIES)
        content = st.text_area("Isi catatan", height=220, placeholder="Tulis poin penting, ide, atau rangkuman…")
        submitted = st.form_submit_button("Simpan catatan", type="primary", use_container_width=True)
    if submitted:
        try:
            db.save_note(title, content, category=category)
            st.session_state.notes_flash = "Catatan tersimpan."
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))


@st.dialog("Isi catatan", width="large")
def view_note_dialog(note_id: int) -> None:
    note = _find_note(note_id)
    if note is None:
        st.warning("Catatan ini sudah tidak tersedia.")
        return
    st.markdown(f"### {note['title']}")
    st.caption(f"{note.get('category') or 'Umum'} · {str(note['updated_at'])[:10]}")
    if note.get("source_name"):
        st.caption(f"Sumber: {note['source_name']}")
    st.text_area("Isi catatan", value=note["content"], height=420, disabled=True, label_visibility="collapsed")


@st.dialog("Edit catatan", width="large")
def edit_note_dialog(note_id: int) -> None:
    note = _find_note(note_id)
    if note is None:
        st.warning("Catatan ini sudah tidak tersedia.")
        return
    note_category = note.get("category") or "Umum"
    category_index = NOTE_CATEGORIES.index(note_category) if note_category in NOTE_CATEGORIES else 0
    with st.form(f"edit_note_dialog_{note_id}"):
        title = st.text_input("Judul", value=note["title"])
        category = st.selectbox("Mata kuliah", NOTE_CATEGORIES, index=category_index)
        content = st.text_area("Isi catatan", value=note["content"], height=320)
        submitted = st.form_submit_button("Simpan perubahan", type="primary", use_container_width=True)
    if submitted:
        try:
            db.save_note(
                title,
                content,
                note_id=note_id,
                source_name=note["source_name"],
                category=category,
            )
            st.session_state.notes_flash = "Catatan diperbarui."
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))


@st.dialog("Hapus catatan", width="small")
def delete_note_dialog(note_id: int) -> None:
    note = _find_note(note_id)
    if note is None:
        st.warning("Catatan ini sudah tidak tersedia.")
        return
    st.write(f'Yakin ingin menghapus **{note["title"]}**? Tindakan ini tidak dapat dibatalkan.')
    confirm_col, cancel_col = st.columns(2)
    if confirm_col.button("Hapus", type="primary", use_container_width=True):
        db.delete_note(note_id)
        st.session_state.notes_flash = "Catatan dihapus."
        st.rerun()
    if cancel_col.button("Batal", use_container_width=True):
        st.rerun()


def notes_page() -> None:
    categories = NOTE_CATEGORIES
    all_notes = db.search_notes()
    today = date.today()
    week_start = today - timedelta(days=today.weekday())
    notes_this_week = sum(
        1
        for note in all_notes
        if datetime.fromisoformat(str(note.get("created_at") or note["updated_at"]).replace("Z", "+00:00")).date() >= week_start
    )
    pdf_notes = sum(1 for note in all_notes if str(note.get("source_name") or "").lower().endswith(".pdf"))

    with st.container(key="smart-notes-page"):
        title_col, action_col = st.columns([1, 0.28], vertical_alignment="center")
        with title_col:
            st.markdown(
                '<div class="notes-page-heading"><h1>Smart Notes</h1>'
                '<p>Simpan ide, rapikan materi, dan ubah PDF menjadi catatan belajar.</p></div>',
                unsafe_allow_html=True,
            )
        with action_col:
            if st.button("+ Catatan baru", type="primary", key="notes_create_button", use_container_width=True):
                create_note_dialog()

        if flash := st.session_state.pop("notes_flash", None):
            st.success(flash)

        stat_values = [
            ("Total catatan", len(all_notes), "description"),
            ("Minggu ini", notes_this_week, "date_range"),
            ("Dari PDF", pdf_notes, "picture_as_pdf"),
        ]
        stat_cols = st.columns(3, gap="small")
        for index, (label, value, icon_name) in enumerate(stat_values):
            with stat_cols[index]:
                with st.container(key=f"notes-stat-{index}"):
                    st.markdown(
                        f'<div class="notes-stat-card"><span class="notes-stat-icon">{icon_name}</span>'
                        f'<span class="notes-stat-value">{value}</span><span class="notes-stat-label">{label}</span></div>',
                        unsafe_allow_html=True,
                    )

        st.markdown('<div class="notes-section-gap"></div>', unsafe_allow_html=True)
        with st.container(key="notes-tabs"):
            selected_tab = st.segmented_control(
                "Pilih tampilan catatan",
                options=["Catatan saya", "Impor PDF"],
                default="Catatan saya",
                label_visibility="collapsed",
                key="notes_view",
                width="stretch",
            )

        if selected_tab == "Catatan saya":
            search_col, sort_col = st.columns([3.5, 1.2], gap="small", vertical_alignment="center")
            with search_col:
                search = st.text_input(
                    "Cari catatan",
                    placeholder="Cari judul atau isi catatan",
                    icon=":material/search:",
                    label_visibility="collapsed",
                    key="notes_search",
                )
            with sort_col:
                sort_order = st.selectbox(
                    "Urutkan",
                    ["Terbaru", "Terlama", "A-Z"],
                    label_visibility="collapsed",
                    key="notes_sort",
                )

            available_categories = ["Semua", *dict.fromkeys(str(note.get("category") or "Umum") for note in all_notes)]
            selected_category = st.pills(
                "Filter mata kuliah",
                options=available_categories,
                default="Semua",
                label_visibility="collapsed",
                key="notes_category_filter",
            )

            notes = db.search_notes(search or "")
            if selected_category and selected_category != "Semua":
                notes = [note for note in notes if (note.get("category") or "Umum") == selected_category]
            if sort_order == "A-Z":
                notes.sort(key=lambda note: str(note["title"]).casefold())
            elif sort_order == "Terlama":
                notes.sort(key=lambda note: str(note["updated_at"]))
            else:
                notes.sort(key=lambda note: str(note["updated_at"]), reverse=True)

            if not all_notes:
                st.markdown(
                    '<div class="notes-empty-state"><span class="material-symbol">edit_note</span>'
                    '<h3>Mulai catatan pertamamu</h3>'
                    '<p>Simpan ide dan materi belajarmu di satu tempat.</p></div>',
                    unsafe_allow_html=True,
                )
                if st.button("Buat catatan", type="primary", key="notes_empty_create"):
                    create_note_dialog()
            elif not notes:
                st.info("Tidak ada catatan yang cocok dengan pencarian atau filter ini.")
            else:
                for start in range(0, len(notes), 3):
                    note_cols = st.columns(3, gap="small")
                    for col_index, note in enumerate(notes[start:start + 3]):
                        with note_cols[col_index]:
                            note_id = int(note["id"])
                            note_category = escape(str(note.get("category") or "Umum"))
                            note_title = escape(str(note["title"]))
                            summary = escape(" ".join(str(note["content"]).split()))
                            date_label = escape(str(note["updated_at"])[:10])
                            with st.container(key=f"note-card-{note_id}"):
                                badge_col, menu_col = st.columns([1, 0.18], vertical_alignment="center")
                                with badge_col:
                                    st.markdown(
                                        f'<span class="notes-category-badge">{note_category}</span>',
                                        unsafe_allow_html=True,
                                    )
                                with menu_col:
                                    with st.popover(
                                        "Menu",
                                        icon=":material/more_vert:",
                                        help="Aksi catatan",
                                        key=f"note-more-{note_id}",
                                    ):
                                        if st.button("Edit", key=f"note-edit-{note_id}", use_container_width=True):
                                            st.session_state.notes_dialog_request = ("edit", note_id)
                                            st.rerun()
                                        if st.button("Hapus", key=f"note-delete-{note_id}", use_container_width=True):
                                            st.session_state.notes_dialog_request = ("delete", note_id)
                                            st.rerun()
                                        if st.button(
                                            "Ringkas dengan Gemini",
                                            key=f"note-summarize-{note_id}",
                                            disabled=not ai_service.is_configured(),
                                            use_container_width=True,
                                        ):
                                            st.session_state.notes_dialog_request = ("summarize", note_id)
                                            st.rerun()
                                st.markdown(f'<h3 class="notes-card-title">{note_title}</h3>', unsafe_allow_html=True)
                                st.markdown(
                                    f'<p class="notes-card-summary">{summary or "Belum ada isi catatan."}</p>',
                                    unsafe_allow_html=True,
                                )
                                st.markdown(
                                    f'<div class="notes-card-date">{date_label}</div>',
                                    unsafe_allow_html=True,
                                )
                                if st.button(
                                    f"Buka catatan {note_title}",
                                    key=f"note-open-{note_id}",
                                    help="Buka catatan lengkap",
                                ):
                                    view_note_dialog(note_id)

            request = st.session_state.pop("notes_dialog_request", None)
            if request:
                action, requested_note_id = request
                if action == "edit":
                    edit_note_dialog(requested_note_id)
                elif action == "delete":
                    delete_note_dialog(requested_note_id)
                elif action == "summarize":
                    note = _find_note(requested_note_id)
                    if note and ai_service.is_configured():
                        with st.spinner("Meringkas catatan…"):
                            try:
                                summary = ai_service.summarize_text(note["content"])
                                db.save_note(
                                    f"Ringkasan — {note['title']}",
                                    summary,
                                    source_name=f"Ringkasan AI dari catatan {note['id']}",
                                    category="Artificial Intelligence",
                                )
                                st.session_state.notes_flash = "Ringkasan disimpan sebagai catatan baru."
                                st.rerun()
                            except (RuntimeError, ValueError) as exc:
                                st.error(str(exc))
                    elif not ai_service.is_configured():
                        st.warning("Tambahkan GEMINI_API_KEY untuk membuat ringkasan AI.")
        else:
            st.markdown(
                '<div class="notes-pdf-intro">Unggah PDF maksimal <strong>10 MB / 100 halaman</strong>. '
                "Teks yang diekstrak dibatasi hingga 24.000 karakter.</div>",
                unsafe_allow_html=True,
            )
            uploaded = st.file_uploader("Pilih materi PDF", type=["pdf"], max_upload_size=10, key="pdf_upload")
            if uploaded:
                if st.button("Ekstrak teks PDF", type="primary", icon=":material/document_scanner:"):
                    try:
                        extracted = pdf_service.extract_pdf_text(uploaded.getvalue())
                        st.session_state.extracted_pdf_text = extracted
                        st.session_state.extracted_pdf_name = uploaded.name
                        st.success(f"Teks berhasil diekstrak ({len(extracted):,} karakter).")
                    except ValueError as exc:
                        st.error(str(exc))
            extracted = st.session_state.get("extracted_pdf_text")
            if extracted:
                st.text_area("Pratinjau hasil ekstraksi", extracted, height=230, disabled=True)
                title = st.text_input("Judul catatan PDF", value=Path(st.session_state.extracted_pdf_name).stem, key="pdf_note_title")
                save_col, summary_col = st.columns(2)
                if save_col.button("Simpan sebagai catatan"):
                    try:
                        db.save_note(title, extracted, source_name=st.session_state.extracted_pdf_name, category="Materi kuliah")
                        st.success("Materi PDF disimpan sebagai catatan.")
                    except ValueError as exc:
                        st.error(str(exc))
                if summary_col.button("Ringkas dengan Gemini", disabled=not ai_service.is_configured()):
                    with st.spinner("Meringkas materi…"):
                        try:
                            summary = ai_service.summarize_text(extracted)
                            st.markdown(summary)
                            db.save_note(
                                f"Ringkasan — {title}",
                                summary,
                                source_name=f"Ringkasan AI dari {st.session_state.extracted_pdf_name}",
                                category="Artificial Intelligence",
                            )
                            st.success("Ringkasan disimpan sebagai catatan baru.")
                        except (RuntimeError, ValueError) as exc:
                            st.error(str(exc))
                if not ai_service.is_configured():
                    st.caption("Atur API key Gemini untuk mengaktifkan ringkasan AI.")


def load_question_bank() -> dict:
    categories: dict[str, list[dict]] = {}
    for question in db.list_quiz_questions():
        categories.setdefault(question["category"], []).append(question)
    return categories


def _quiz_category_icon(category: str) -> str:
    return {
        "Python": ":material/code:",
        "Database": ":material/storage:",
        "Artificial Intelligence": ":material/psychology:",
    }.get(category, ":material/school:")


def _quiz_preview_card(question: dict, total: int) -> None:
    options = question["options"][:4]
    option_rows = []
    for index, option in enumerate(options):
        selected_class = " is-selected" if index == 1 else ""
        selected_label = '<span class="quiz-preview-selected">Dipilih</span>' if index == 1 else ""
        option_rows.append(
            f'<div class="quiz-preview-option{selected_class}">'
            f'<span class="quiz-preview-letter">{"ABCD"[index]}</span>'
            f'<span>{escape(str(option))}</span>'
            f"{selected_label}"
            "</div>"
        )
    st.markdown(
        '<section class="quiz-preview-card">'
        '<div class="quiz-preview-kicker">PRATINJAU SOAL</div>'
        f'<div class="quiz-preview-count">Soal 1 dari {total}</div>'
        '<div class="quiz-preview-progress"><span></span></div>'
        f'<h3>{escape(str(question["question"]))}</h3>'
        f'<div class="quiz-preview-options">{"".join(option_rows)}</div>'
        "</section>",
        unsafe_allow_html=True,
    )


def quiz_page() -> None:
    st.markdown(
        '<section class="quiz-hero">'
        '<div class="quiz-hero-copy">'
        '<div class="quiz-hero-eyebrow">UJI PEMAHAMANMU</div>'
        '<h1>Kuis Interaktif</h1>'
        '<p>Uji pemahamanmu, lihat pembahasan, dan pantau perkembangan nilai.</p>'
        "</div>"
        '<span class="quiz-hero-circle quiz-hero-circle-one"></span>'
        '<span class="quiz-hero-circle quiz-hero-circle-two"></span>'
        "</section>",
        unsafe_allow_html=True,
    )
    quiz_source = st.session_state.get("quiz_source_material")
    if quiz_source:
        with st.container(key="quiz-ai-source"):
            st.subheader("Bahan dari AI Study Assistant")
            source_title = st.session_state.get("quiz_source_title", "")
            if source_title:
                st.caption(f"Sumber pertanyaan: {source_title}")
            st.markdown(str(quiz_source))
            st.info(
                "TODO: pembuatan kuis otomatis dari bahan bebas belum tersedia. "
                "Bahan ini ditampilkan agar dapat digunakan sebagai referensi saat mengerjakan kuis."
            )
            if st.button("Sembunyikan bahan", key="hide_quiz_ai_source"):
                st.session_state.pop("quiz_source_material", None)
                st.session_state.pop("quiz_source_title", None)
                st.rerun()
    bank = load_question_bank()
    if not bank:
        st.warning("Belum ada soal kuis yang tersedia.")
        return
    if not st.session_state.get("quiz_active", False):
        categories = list(bank)
        category = st.session_state.get("quiz_selected_category")
        if category not in bank:
            category = categories[0]
            st.session_state.quiz_selected_category = category
        with st.container(key="quiz-landing-layout"):
            left_col, right_col = st.columns([1.05, 0.95], gap="large")
            with left_col:
                with st.container(key="quiz-picker-card"):
                    st.markdown(
                        '<div class="quiz-section-heading"><h2>Pilih kategori</h2></div>',
                        unsafe_allow_html=True,
                    )
                    for index, item in enumerate(categories):
                        selected = item == category
                        container_key = f"quiz-category-selected-{index}" if selected else f"quiz-category-unselected-{index}"
                        with st.container(key=container_key):
                            if st.button(
                                item,
                                key=f"quiz_category_{index}",
                                icon=_quiz_category_icon(item),
                                type="secondary",
                                use_container_width=True,
                            ):
                                st.session_state.quiz_selected_category = item
                                st.rerun()
                    st.markdown(
                        '<div class="quiz-info-pills">'
                        f'<span>{len(bank[category])} soal</span>'
                        '<span>Pilihan ganda</span>'
                        '<span>Hasil langsung dengan pembahasan</span>'
                        "</div>",
                        unsafe_allow_html=True,
                    )
                    if st.button("Mulai kuis", type="primary", key="start_quiz"):
                        st.session_state.quiz_category = category
                        st.session_state.quiz_answers = {}
                        st.session_state.quiz_feedback_index = None
                        st.session_state.quiz_active = True
                        st.session_state.quiz_finished = False
                        st.rerun()
            with right_col:
                _quiz_preview_card(bank[category][0], len(bank[category]))
    else:
        category = st.session_state.quiz_category
        questions = bank[category]
        if not st.session_state.get("quiz_finished", False):
            answers = st.session_state.quiz_answers
            progress = len(answers) / len(questions)
            st.progress(progress, text=f"{len(answers)} dari {len(questions)} soal dijawab")
            feedback_index = st.session_state.get("quiz_feedback_index")
            if feedback_index is not None:
                question = questions[feedback_index]
                selected = answers[feedback_index]
                correct = question["answer"]
                if selected == correct:
                    st.success("Benar! Jawabanmu tepat.")
                else:
                    st.error(f"Belum tepat. Jawaban yang benar: {question['options'][correct]}")
                st.markdown(
                    '<div class="quiz-explanation">'
                    '<strong>Pembahasan</strong>'
                    f'<p>{escape(str(question["explanation"]))}</p>'
                    "</div>",
                    unsafe_allow_html=True,
                )
                if len(answers) == len(questions):
                    continue_label = "Lihat hasil akhir"
                else:
                    continue_label = "Soal berikutnya"
                if st.button(continue_label, type="primary", key="quiz_continue"):
                    next_index = next((idx for idx in range(len(questions)) if idx not in answers), None)
                    if next_index is None:
                        score = score_answers(questions, answers)
                        attempt = [
                            {"question_index": i, "selected_index": answers[i], "correct_index": q["answer"]}
                            for i, q in enumerate(questions)
                        ]
                        db.save_quiz_attempt(category, score, len(questions), attempt)
                        st.session_state.quiz_finished = True
                    else:
                        st.session_state.quiz_feedback_index = None
                    st.rerun()
            else:
                question_index = next((idx for idx in range(len(questions)) if idx not in answers), None)
                if question_index is not None:
                    question = questions[question_index]
                    st.markdown(
                        f'<div class="quiz-question-heading"><span>SOAL {question_index + 1}</span>'
                        f'<strong>Soal {question_index + 1} dari {len(questions)}</strong></div>'
                        f'<h2 class="quiz-question-title">{escape(str(question["question"]))}</h2>',
                        unsafe_allow_html=True,
                    )
                    with st.container(key="quiz-answer-options"):
                        selected = st.radio(
                            "Pilih jawaban",
                            question["options"],
                            key=f"quiz_answer_{question_index}",
                            index=None,
                            label_visibility="collapsed",
                        )
                    if st.button(
                        "Kunci jawaban",
                        type="primary",
                        disabled=selected is None,
                        key=f"lock_answer_{question_index}",
                    ):
                        st.session_state.quiz_answers[question_index] = question["options"].index(selected)
                        st.session_state.quiz_feedback_index = question_index
                        st.rerun()
            if st.button(
                "Batalkan kuis",
                key="cancel_quiz",
                on_click=lambda: st.session_state.update(
                    quiz_active=False,
                    quiz_finished=False,
                    quiz_answers={},
                    quiz_feedback_index=None,
                ),
            ):
                st.rerun()
        else:
            answers = st.session_state.quiz_answers
            score = score_answers(questions, answers)
            st.success(f"Kuis selesai! Skormu **{score}/{len(questions)}** ({score / len(questions) * 100:.0f}%).")
            st.progress(score / len(questions))
            st.subheader("Review jawaban")
            for idx, question in enumerate(questions):
                correct = question["answer"]
                selected = answers[idx]
                with st.expander(f"{'✅' if selected == correct else '❌'} Soal {idx + 1}: {question['question']}"):
                    st.write(f"Jawabanmu: **{question['options'][selected]}**")
                    st.write(f"Jawaban benar: **{question['options'][correct]}**")
                    st.caption(question["explanation"])
            if st.button("Coba kuis lain", type="primary"):
                st.session_state.quiz_active = False
                st.session_state.quiz_finished = False
                st.session_state.quiz_feedback_index = None
                st.rerun()
    history = db.list_quiz_attempts(limit=10)
    if history:
        st.markdown('<div class="section-title">Riwayat kuis</div>', unsafe_allow_html=True)
        st.dataframe(pd.DataFrame([{"Kategori": q["category"], "Nilai": f'{q["score"]}/{q["total"]}', "Waktu": q["completed_at"][:16]} for q in history]), hide_index=True, use_container_width=True)


def planner_page() -> None:
    st.markdown(
        '<section class="planner-hero">'
        '<div class="planner-hero-copy">'
        '<div class="planner-hero-eyebrow">RENCANAKAN BELAJARMU</div>'
        '<h1>Study Planner</h1>'
        '<p>Atur prioritas, pantau tenggat, dan selesaikan target belajarmu.</p>'
        "</div>"
        '<span class="planner-hero-circle planner-hero-circle-one"></span>'
        '<span class="planner-hero-circle planner-hero-circle-two"></span>'
        "</section>",
        unsafe_allow_html=True,
    )
    tasks = db.list_tasks()
    if tasks:
        today = date.today().isoformat()
        overdue = [t for t in tasks if t["status"] != "Selesai" and t["due_date"] and t["due_date"] < today]
        soon = [t for t in tasks if t["status"] != "Selesai" and t["due_date"] and today <= t["due_date"] <= (date.today() + timedelta(days=2)).isoformat()]
        if overdue:
            st.error(f"⚠️ {len(overdue)} tugas melewati deadline. Prioritaskan tugas yang terlambat.")
        elif soon:
            st.warning(f"⏳ {len(soon)} tugas memiliki deadline dalam 2 hari ke depan.")
    with st.container(key="planner-layout"):
        create_col, list_col = st.columns([1.05, 0.95], gap="large")
        with create_col:
            with st.container(key="planner-create-card"):
                st.markdown(
                    '<div class="planner-panel-title"><span class="planner-add-icon">+</span>'
                    '<h2>Tambah tugas baru</h2></div>',
                    unsafe_allow_html=True,
                )
                with st.form("create_task_form", clear_on_submit=True):
                    title = st.text_input("Nama tugas", placeholder="Contoh: Ringkas bab 3")
                    description = st.text_area("Deskripsi (opsional)", placeholder="Tambahkan catatan singkat")
                    due = st.date_input("Deadline", value=None, format="MM/DD/YYYY")
                    with st.container(key="planner-priority-pills"):
                        priority = st.pills(
                            "Prioritas",
                            options=["Rendah", "Sedang", "Tinggi"],
                            default="Sedang",
                            key="planner_new_priority",
                        )
                    if st.form_submit_button("Tambah tugas", type="primary", key="planner_add_task"):
                        if priority is None:
                            st.error("Pilih prioritas tugas.")
                        else:
                            try:
                                db.create_task(title, description, due.isoformat() if due else None, priority)
                                st.success("Tugas berhasil ditambahkan.")
                                st.rerun()
                            except ValueError as exc:
                                st.error(str(exc))
        with list_col:
            with st.container(key="planner-list-card"):
                st.markdown('<h2 class="planner-list-title">Daftar tugas</h2>', unsafe_allow_html=True)
                with st.container(key="planner-filter-pills"):
                    filter_status = st.pills(
                        "Filter status",
                        options=["Semua", "Belum selesai", "Selesai"],
                        default="Semua",
                        key="planner_status_filter",
                    )
                if filter_status in (None, "Semua"):
                    visible_tasks = tasks
                elif filter_status == "Belum selesai":
                    visible_tasks = [task for task in tasks if task["status"] != "Selesai"]
                else:
                    visible_tasks = [task for task in tasks if task["status"] == "Selesai"]

                if not visible_tasks:
                    st.markdown(
                        '<div class="planner-empty-state">'
                        '<span class="planner-empty-icon">calendar_month</span>'
                        '<strong>Belum ada tugas</strong>'
                        '<p>Belum ada tugas pada filter ini. Tambahkan tugas baru untuk mulai merencanakan belajarmu.</p>'
                        "</div>",
                        unsafe_allow_html=True,
                    )
                for task in visible_tasks:
                    due_label = task["due_date"] or "Tanpa deadline"
                    demo_label = " · Demo" if task["is_demo"] else ""
                    with st.container(key=f"planner-task-card-{task['id']}"):
                        with st.expander(
                            f'{task["title"]} · {due_label} · {task["priority"]} · {task["status"]}{demo_label}'
                        ):
                            with st.form(f"task_{task['id']}"):
                                title = st.text_input("Judul", value=task["title"])
                                description = st.text_area("Deskripsi", value=task["description"])
                                due = st.date_input(
                                    "Deadline",
                                    value=date.fromisoformat(task["due_date"]) if task["due_date"] else None,
                                    format="MM/DD/YYYY",
                                    key=f"due_{task['id']}",
                                )
                                priority = st.selectbox(
                                    "Prioritas",
                                    ["Rendah", "Sedang", "Tinggi"],
                                    index=["Rendah", "Sedang", "Tinggi"].index(task["priority"]),
                                    key=f"priority_{task['id']}",
                                )
                                status = st.selectbox(
                                    "Status",
                                    ["Belum mulai", "Sedang dikerjakan", "Selesai"],
                                    index=["Belum mulai", "Sedang dikerjakan", "Selesai"].index(task["status"]),
                                    key=f"status_{task['id']}",
                                )
                                col_save, col_delete = st.columns(2)
                                if col_save.form_submit_button("Simpan perubahan"):
                                    try:
                                        db.update_task(
                                            task["id"],
                                            title,
                                            description,
                                            due.isoformat() if due else None,
                                            priority,
                                            status,
                                        )
                                        st.success("Tugas diperbarui.")
                                        st.rerun()
                                    except ValueError as exc:
                                        st.error(str(exc))
                                if col_delete.form_submit_button("Hapus tugas"):
                                    db.delete_task(task["id"])
                                    st.rerun()


def pomodoro_page() -> None:
    st.markdown(
        '<section class="pomodoro-hero">'
        '<div class="pomodoro-hero-copy">'
        '<div class="pomodoro-hero-eyebrow">FOKUS DAN REHAT</div>'
        '<h1>Pomodoro Timer</h1>'
        '<p>Belajar fokus dalam interval singkat, lalu beri waktu untuk rehat.</p>'
        "</div>"
        '<span class="pomodoro-hero-circle pomodoro-hero-circle-one"></span>'
        '<span class="pomodoro-hero-circle pomodoro-hero-circle-two"></span>'
        "</section>",
        unsafe_allow_html=True,
    )
    timer = _pomodoro_state()
    if "pomodoro_preset" not in st.session_state:
        if timer["duration"] in {10, 50}:
            st.session_state.pomodoro_preset = "Fokus panjang"
        elif timer["duration"] in {5, 25}:
            st.session_state.pomodoro_preset = "Pomodoro"
        else:
            st.session_state.pomodoro_preset = "Custom"
    preset = st.session_state.pomodoro_preset
    if preset == "Pomodoro":
        focus_minutes, break_minutes = 25, 5
    elif preset == "Fokus panjang":
        focus_minutes, break_minutes = 50, 10
    else:
        focus_minutes = int(st.session_state.get("pomodoro_custom_focus_minutes", 25))
        break_minutes = int(st.session_state.get("pomodoro_custom_break_minutes", 5))

    if not timer["running"] and timer.get("saved"):
        if timer["mode"] == "Fokus":
            timer["mode"] = "Istirahat"
            timer["duration"] = break_minutes
        else:
            timer["mode"] = "Fokus"
            timer["duration"] = focus_minutes
        timer["paused_remaining"] = 0
        timer["saved"] = False

    duration = (
        int(timer["duration"])
        if timer["running"] or timer.get("paused_remaining")
        else break_minutes if timer["mode"] == "Istirahat" else focus_minutes
    )
    subject = timer["subject"]
    with st.container(key="pomodoro-layout"):
        settings_col, timer_col = st.columns([0.95, 1.05], gap="large")
        with settings_col:
            with st.container(key="pomodoro-settings-card"):
                st.markdown(
                    '<h2 class="pomodoro-settings-title">Atur sesi</h2>'
                    '<div class="pomodoro-field-label">Pilih preset</div>',
                    unsafe_allow_html=True,
                )
                short_col, long_col = st.columns(2, gap="small")
                with short_col:
                    selected_class = "selected" if preset == "Pomodoro" else "unselected"
                    with st.container(key=f"pomodoro-preset-{selected_class}-short"):
                        if st.button(
                            "Pomodoro",
                            key="pomodoro_preset_short",
                            disabled=timer["running"],
                            use_container_width=True,
                        ):
                            st.session_state.pomodoro_preset = "Pomodoro"
                            st.rerun()
                        st.caption("25 menit fokus / 5 menit rehat")
                with long_col:
                    selected_class = "selected" if preset == "Fokus panjang" else "unselected"
                    with st.container(key=f"pomodoro-preset-{selected_class}-long"):
                        if st.button(
                            "Fokus panjang",
                            key="pomodoro_preset_long",
                            disabled=timer["running"],
                            use_container_width=True,
                        ):
                            st.session_state.pomodoro_preset = "Fokus panjang"
                            st.rerun()
                        st.caption("50 menit fokus / 10 menit rehat")
                selected_class = "selected" if preset == "Custom" else "unselected"
                with st.container(key=f"pomodoro-preset-{selected_class}-custom"):
                    if st.button(
                        "Custom",
                        key="pomodoro_preset_custom",
                        disabled=timer["running"],
                        use_container_width=True,
                    ):
                        st.session_state.pomodoro_preset = "Custom"
                        st.rerun()
                    st.caption("Atur durasi fokus dan istirahat sendiri")
                if preset == "Custom":
                    custom_focus_col, custom_break_col = st.columns(2, gap="small")
                    with custom_focus_col:
                        focus_minutes = st.number_input(
                            "Fokus (menit)",
                            min_value=1,
                            max_value=180,
                            value=focus_minutes,
                            step=1,
                            disabled=timer["running"],
                            key="pomodoro_custom_focus_minutes",
                        )
                    with custom_break_col:
                        break_minutes = st.number_input(
                            "Istirahat (menit)",
                            min_value=1,
                            max_value=60,
                            value=break_minutes,
                            step=1,
                            disabled=timer["running"],
                            key="pomodoro_custom_break_minutes",
                        )
                subject = st.text_input(
                    "Mata pelajaran / fokus",
                    value=timer["subject"],
                    placeholder="Contoh: Persiapan ujian biologi",
                    disabled=timer["running"],
                    key="pomodoro_subject",
                )
                st.markdown(
                    '<div class="pomodoro-note">Timer tetap menghitung waktu saat halaman dirender ulang. '
                    'Sesi fokus tersimpan otomatis setelah selesai. Notifikasi latar belakang tidak digunakan.</div>',
                    unsafe_allow_html=True,
                )

        with timer_col:
            with st.container(key="pomodoro-timer-card"):
                status_col, mode_col = st.columns([0.8, 1.2], vertical_alignment="center")
                with status_col:
                    st.markdown(
                        '<span class="pomodoro-active-badge">SESI AKTIF</span>',
                        unsafe_allow_html=True,
                    )
                with mode_col:
                    st.markdown(
                        f'<div class="pomodoro-mode-label">Mode: <strong>{timer["mode"]} · {duration} menit</strong></div>',
                        unsafe_allow_html=True,
                    )
                if timer.get("completion_notice"):
                    st.success(timer["completion_notice"])

                def render_timer_ring(remaining_seconds: int, phase_label: str) -> None:
                    total_seconds = max(1, duration * 60)
                    progress = min(1.0, max(0.0, 1 - remaining_seconds / total_seconds))
                    circumference = 565.49
                    dash_offset = circumference * (1 - progress)
                    minutes, seconds = divmod(remaining_seconds, 60)
                    st.markdown(
                        '<div class="pomodoro-clock">'
                        '<svg viewBox="0 0 200 200" aria-hidden="true">'
                        '<circle class="pomodoro-clock-track" cx="100" cy="100" r="90"></circle>'
                        f'<circle class="pomodoro-clock-progress" cx="100" cy="100" r="90" '
                        f'style="stroke-dasharray:{circumference};stroke-dashoffset:{dash_offset}"></circle>'
                        "</svg>"
                        f'<div class="pomodoro-clock-copy"><span>{timer["mode"]}</span>'
                        f'<strong>{minutes:02d}:{seconds:02d}</strong><small>{phase_label}</small></div>'
                        "</div>",
                        unsafe_allow_html=True,
                    )

                if timer["running"]:
                    @st.fragment(run_every="1s")
                    def timer_display() -> None:
                        remaining_seconds = max(0, int(timer["ends_at"] - time.time()))
                        render_timer_ring(remaining_seconds, "Sedang berjalan")
                        if remaining_seconds == 0 and not timer["saved"]:
                            completed = datetime.now()
                            if timer["mode"] == "Fokus":
                                db.save_study_session(
                                    timer["subject"] or "Belajar mandiri",
                                    timer["duration"],
                                    datetime.fromtimestamp(timer["started_at"]),
                                    completed,
                                )
                                timer["saved"] = True
                                timer["completion_notice"] = "Sesi fokus selesai dan tersimpan! Saatnya istirahat ☕"
                            else:
                                timer["saved"] = True
                                timer["completion_notice"] = "Waktu istirahat selesai. Siap fokus kembali?"
                            timer["running"] = False
                            st.rerun()

                    timer_display()
                    if st.button("Jeda", key="pomodoro_pause", use_container_width=True):
                        timer["running"] = False
                        timer["paused_remaining"] = max(0, int(timer["ends_at"] - time.time()))
                        st.rerun()
                else:
                    remaining = int(timer.get("paused_remaining") or 0)
                    initial = remaining if remaining else duration * 60
                    render_timer_ring(initial, "Dijeda" if remaining else "Siap mulai")
                    start_col, reset_col = st.columns([1.2, 0.8], gap="small")
                    start_label = "Lanjutkan" if remaining else "Mulai fokus"
                    if start_col.button(
                        start_label,
                        type="primary",
                        use_container_width=True,
                        key="pomodoro_start",
                    ):
                        timer["mode"] = timer["mode"] if remaining else "Fokus"
                        timer["duration"] = (
                            break_minutes if timer["mode"] == "Istirahat" else focus_minutes
                        ) if not remaining else timer["duration"]
                        timer["subject"] = subject.strip() or "Belajar mandiri"
                        timer["started_at"] = time.time()
                        timer["ends_at"] = time.time() + (remaining or timer["duration"] * 60)
                        timer["running"] = True
                        timer["saved"] = False
                        timer["completion_notice"] = None
                        timer["paused_remaining"] = 0
                        st.rerun()
                    if reset_col.button(
                        "Reset",
                        use_container_width=True,
                        key="pomodoro_reset",
                    ):
                        timer.update(
                            running=False,
                            mode="Fokus",
                            duration=focus_minutes,
                            ends_at=None,
                            started_at=None,
                            saved=False,
                            completion_notice=None,
                            paused_remaining=0,
                        )
                        st.rerun()
    sessions = db.list_study_sessions(limit=5)
    if sessions:
        st.markdown('<div class="section-title">Sesi terbaru</div>', unsafe_allow_html=True)
        st.dataframe(pd.DataFrame([{"Fokus": s["subject"], "Durasi": f'{s["duration_minutes"]} menit', "Selesai": s["completed_at"][:16]} for s in sessions]), hide_index=True, use_container_width=True)


def analytics_page() -> None:
    st.markdown(
        '<section class="analytics-hero">'
        '<div class="analytics-hero-copy">'
        '<div class="analytics-hero-eyebrow">KEBIASAAN BELAJARMU</div>'
        '<h1>Learning Analytics</h1>'
        '<p>Lihat kebiasaan belajarmu dan temukan insight untuk langkah berikutnya.</p>'
        "</div>"
        '<span class="analytics-hero-circle analytics-hero-circle-one"></span>'
        '<span class="analytics-hero-circle analytics-hero-circle-two"></span>'
        "</section>",
        unsafe_allow_html=True,
    )
    data = db.get_dashboard_data()
    with st.container(key="analytics-range-row"):
        label_col, filter_col = st.columns([0.6, 3.4], vertical_alignment="center")
        with label_col:
            st.markdown('<div class="analytics-range-label">Rentang analitik</div>', unsafe_allow_html=True)
        with filter_col:
            selected_range = st.pills(
                "Rentang analitik",
                options=["7 hari", "30 hari", "90 hari", "Semua waktu"],
                default="30 hari",
                label_visibility="collapsed",
                key="analytics_range_filter",
            )
    range_label = selected_range or "30 hari"
    sessions = db.list_study_sessions()
    quizzes = db.list_quiz_attempts()
    day_count = {"7 hari": 7, "30 hari": 30, "90 hari": 90}.get(range_label)
    if day_count:
        threshold = date.today() - timedelta(days=day_count - 1)
        sessions = [item for item in sessions if str(item["completed_at"])[:10] >= threshold.isoformat()]
        quizzes = [item for item in quizzes if str(item["completed_at"])[:10] >= threshold.isoformat()]
    minutes = sum(int(item["duration_minutes"]) for item in sessions)
    quiz_average = sum(item["score"] / item["total"] * 100 for item in quizzes if item["total"]) / max(1, sum(bool(item["total"]) for item in quizzes))
    completed = int(data["tasks"].get("Selesai", 0))
    task_total = sum(int(count) for count in data["tasks"].values())
    task_caption = f"{completed / task_total * 100:.0f}% completion" if task_total else "Belum ada tugas"
    stats = [
        ("Total sesi belajar", str(len(sessions)), "", "indigo"),
        ("Total waktu fokus", f"{minutes // 60} jam {minutes % 60} menit", "", "green"),
        ("Rata-rata nilai", f"{quiz_average:.0f}%", "", "orange"),
        ("Tugas selesai", f"{completed}/{task_total}", task_caption, "pink"),
    ]
    with st.container(key="analytics-stat-grid"):
        stat_columns = st.columns(4, gap="small")
        for column, (label, value, caption, accent) in zip(stat_columns, stats):
            with column:
                st.markdown(
                    f'<div class="analytics-stat-card accent-{accent}">'
                    '<span class="analytics-stat-accent"></span>'
                    f'<span class="analytics-stat-label">{escape(label)}</span>'
                    f'<strong>{escape(value)}</strong>'
                    f'<small>{escape(caption)}</small>'
                    "</div>",
                    unsafe_allow_html=True,
                )

    with st.container(key="analytics-chart-grid"):
        chart_left, chart_right = st.columns(2, gap="large")
        with chart_left:
            with st.container(key="analytics-activity-card"):
                st.markdown('<h2 class="analytics-card-title">Aktivitas belajar</h2>', unsafe_allow_html=True)
                if sessions:
                    frame = pd.DataFrame(sessions)
                    frame["Tanggal"] = pd.to_datetime(frame["completed_at"]).dt.date
                    grouped = frame.groupby("Tanggal", as_index=False)["duration_minutes"].sum()
                    chart = px.bar(grouped, x="Tanggal", y="duration_minutes", labels={"duration_minutes": "Menit fokus"})
                    chart.update_traces(marker_color="#635BEB", marker_cornerradius=7)
                    chart.update_layout(margin=dict(l=0, r=0, t=10, b=0), height=260, paper_bgcolor="rgba(0,0,0,0)")
                    st.plotly_chart(chart, use_container_width=True)
                else:
                    st.markdown(
                        '<div class="analytics-empty-state">'
                        '<span class="analytics-empty-icon">bar_chart</span>'
                        '<strong>Belum ada aktivitas</strong>'
                        '<p>Selesaikan sesi Pomodoro untuk melihat aktivitas belajar.</p>'
                        "</div>",
                        unsafe_allow_html=True,
                    )
        with chart_right:
            with st.container(key="analytics-quiz-card"):
                st.markdown('<h2 class="analytics-card-title">Perkembangan nilai</h2>', unsafe_allow_html=True)
                if quizzes:
                    frame = pd.DataFrame(quizzes)
                    frame["Nilai (%)"] = frame["score"] / frame["total"] * 100
                    frame["Percobaan"] = range(1, len(frame) + 1)
                    chart = px.line(frame, x="Percobaan", y="Nilai (%)", markers=True, color_discrete_sequence=["#8B5CF6"])
                    chart.update_layout(yaxis_range=[0, 100], margin=dict(l=0, r=0, t=10, b=0), height=260, paper_bgcolor="rgba(0,0,0,0)")
                    st.plotly_chart(chart, use_container_width=True)
                else:
                    st.markdown(
                        '<div class="analytics-empty-state">'
                        '<span class="analytics-empty-icon">show_chart</span>'
                        '<strong>Belum ada nilai</strong>'
                        '<p>Selesaikan kuis untuk melihat perkembangan nilai.</p>'
                        "</div>",
                        unsafe_allow_html=True,
                    )
    if sessions:
        pie = pd.DataFrame(sessions).groupby("subject", as_index=False)["duration_minutes"].sum()
        with st.container(key="analytics-distribution-card"):
            st.markdown('<h2 class="analytics-card-title">Distribusi waktu per fokus</h2>', unsafe_allow_html=True)
            chart = px.pie(pie, names="subject", values="duration_minutes", hole=.58, color_discrete_sequence=["#4F46E5", "#8B5CF6", "#A78BFA", "#C4B5FD", "#DDD6FE"])
            chart.update_layout(height=330, margin=dict(l=0, r=0, t=10, b=0), paper_bgcolor="rgba(0,0,0,0)")
            st.plotly_chart(chart, use_container_width=True)
    if minutes >= 120 and quiz_average >= 80:
        insight = "Insight: Konsistensi dan pemahamanmu sudah kuat. Pertahankan ritme dan coba tantangan baru!"
    elif minutes >= 60:
        insight = "Insight: Progres belajarmu mulai terbentuk. Pecah target besar menjadi sesi fokus yang konsisten."
    else:
        insight = "Insight: Setiap menit berarti. Mulai satu sesi fokus 25 menit untuk membangun momentum."
    with st.container(key="analytics-insight-card"):
        icon_col, copy_col, action_col = st.columns([0.5, 5, 1.5], vertical_alignment="center")
        with icon_col:
            st.markdown('<div class="analytics-insight-icon">lightbulb</div>', unsafe_allow_html=True)
        with copy_col:
            st.markdown(
                '<div class="analytics-insight-copy"><span>INSIGHT</span>'
                f'<p>{escape(insight)}</p></div>',
                unsafe_allow_html=True,
            )
        with action_col:
            if st.button("Mulai sesi fokus", type="primary", key="analytics_start_focus"):
                _navigate_dashboard("Pomodoro")


def landing_page() -> None:
    if "auth_mode" not in st.session_state:
        st.session_state.auth_mode = "login"

    if st.session_state.auth_mode == "login":
        with st.container(key="login-page"):
            st.markdown(
                f'<div class="login-brand"><img class="brand-mark" src="{LOGO_DATA_URI}" alt="Logo EduMind"></div>',
                unsafe_allow_html=True,
            )
            with st.container(key="login_card"):
                st.markdown(
                    '<h1 class="login-title">Selamat datang kembali</h1>'
                    '<p class="login-subtitle">Masuk untuk melanjutkan belajarmu.</p>',
                    unsafe_allow_html=True,
                )
                with st.form("login_form"):
                    email = st.text_input("Email", placeholder="nama@email.com", key="login_email")
                    with st.container(key="password-field"):
                        st.markdown(
                            '<div class="password-label-row"><span>Password</span>'
                            '<span class="forgot-password-placeholder">Lupa password?</span></div>',
                            unsafe_allow_html=True,
                        )
                        password = st.text_input(
                            "Password",
                            type="password",
                            placeholder="Minimal 8 karakter",
                            label_visibility="collapsed",
                            key="login_password",
                        )
                    st.markdown(
                        '<label class="login-remember-row"><input type="checkbox">'
                        '<span>Ingat saya di perangkat ini</span></label>',
                        unsafe_allow_html=True,
                    )
                    login_clicked = st.form_submit_button("Masuk", type="primary", use_container_width=True)
                if login_clicked:
                    try:
                        user = db.authenticate_user(email, password)
                        if user:
                            st.session_state.user = user
                            db.set_current_user(int(user["id"]))
                            st.rerun()
                        st.error("Email atau password salah.")
                    except RuntimeError as exc:
                        st.error(str(exc))
                with st.container(key="register-cta"):
                    if st.button("Register", key="show_register"):
                        st.session_state.auth_mode = "register"
                        st.rerun()
            st.markdown(
                '<div class="login-feature-pills"><span>Smart Notes</span><span>Kuis Interaktif</span>'
                '<span>Pomodoro</span></div>'
                '<p class="login-privacy-note">Data belajarmu tersimpan pribadi dan aman.</p>',
                unsafe_allow_html=True,
            )
        return

    with st.container(key="register-page"):
        st.markdown(
            f'<div class="login-brand"><img class="brand-mark" src="{LOGO_DATA_URI}" alt="Logo EduMind"></div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            '<h1 class="login-title">Daftar ke EduMind</h1>'
            '<p class="login-subtitle">Buat akun untuk mulai belajar.</p>',
            unsafe_allow_html=True,
        )
        with st.form("register_form"):
            name = st.text_input("Nama", key="register_name")
            email = st.text_input("Email", key="register_email")
            password = st.text_input("Password", type="password", key="register_password")
            confirm_password = st.text_input("Konfirmasi Password", type="password", key="register_confirm_password")
            register_clicked = st.form_submit_button("Daftar", type="primary", use_container_width=True)
        if register_clicked:
            if password != confirm_password:
                st.error("Konfirmasi password tidak sama.")
            else:
                try:
                    user_id = db.create_user(name, email, password)
                    user = db.authenticate_user(email, password)
                    if user is None:
                        raise RuntimeError("Akun berhasil dibuat, tetapi tidak dapat masuk.")
                    st.session_state.user = user
                    db.set_current_user(user_id)
                    st.rerun()
                except (RuntimeError, ValueError) as exc:
                    st.error(str(exc))
        if st.button("Sudah punya akun? Masuk", use_container_width=True, key="show_login"):
            st.session_state.auth_mode = "login"
            st.rerun()


load_css()
if "user" not in st.session_state:
    landing_page()
    st.stop()

db.set_current_user(int(st.session_state.user["id"]))
current_page = sidebar()
if st.session_state.get("show_tour"):
    st.info("Tur singkat: jelajahi Dashboard, coba kuis, buat catatan, atur tugas, lalu mulai timer fokus. Data demo ditandai terpisah dan bisa direset.", icon="🎓")
    st.session_state.show_tour = False

page_key = current_page
pages = {
    "Dashboard": dashboard,
    "AI Assistant": study_assistant,
    "Smart Notes": notes_page,
    "Kuis Interaktif": quiz_page,
    "Study Planner": planner_page,
    "Pomodoro": pomodoro_page,
    "Learning Analytics": analytics_page,
}
pages[page_key]()
