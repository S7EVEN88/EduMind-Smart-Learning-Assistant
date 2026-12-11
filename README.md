# EduMind — AI Personal Learning Assistant

EduMind adalah aplikasi belajar pribadi berbasis Python 3.11+, Streamlit, XAMPP MariaDB/MySQL, Pandas, Plotly, PyMuPDF, dan Gemini API. UI menyediakan landing page, registrasi/login, dashboard, kuis, planner, catatan, Pomodoro, analytics, dan demo expo. Tiap akun memiliki data terpisah berdasarkan `user_id`; password disimpan sebagai bcrypt hash.

## 1. Prasyarat Windows

- Python 3.11 atau lebih baru.
- XAMPP dengan MariaDB/MySQL.
- Google Chrome (opsional; script menggunakan browser default jika tidak ditemukan).
- API key Gemini hanya diperlukan untuk jawaban AI dan ringkasan.

## 2. Instalasi dan konfigurasi database

1. Pasang Python dari [python.org](https://www.python.org/downloads/) dan aktifkan opsi **Add Python to PATH**.
2. Jalankan XAMPP Control Panel dan klik **Start** pada **MySQL**.
3. Buka `http://localhost/phpmyadmin`.
4. Pada tab **SQL**, buat database dan user aplikasi dengan password pilihanmu (ganti nilai contoh sebelum menjalankan):

```sql
CREATE DATABASE IF NOT EXISTS edumind_db
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'edumind_user'@'localhost'
  IDENTIFIED BY 'GANTI_DENGAN_PASSWORD_KUAT';
GRANT SELECT, INSERT, UPDATE, DELETE
  ON edumind_db.* TO 'edumind_user'@'localhost';
FLUSH PRIVILEGES;
```

5. Pilih database `edumind_db` di phpMyAdmin, buka tab **Import**, dan impor [database/edumind_db.sql](database/edumind_db.sql).
6. Di PowerShell, siapkan environment dan dependency:

```powershell
cd C:\path\ke\EduMind-Smart-Learning-Assistant
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

7. Isi `.env` dengan kredensial yang sama dan, jika dipakai, API key Gemini:

```dotenv
DB_HOST=localhost
DB_PORT=3306
DB_NAME=edumind_db
DB_USER=edumind_user
DB_PASSWORD=password_yang_dibuat_di_phpmyadmin
GEMINI_API_KEY=
```

Model Gemini ditetapkan di `services/ai_service.py` (default `gemini-3.5-flash-lite`). Alternatif konfigurasi adalah menyalin `.streamlit/secrets.toml.example` menjadi `.streamlit/secrets.toml`, lalu mengganti `ISI_DI_SINI` dengan API key. Aplikasi membaca `st.secrets["GEMINI_API_KEY"]` lebih dahulu, lalu variabel lingkungan `GEMINI_API_KEY`. Mulai ulang Streamlit setelah mengubah konfigurasi.

Jika belum mengatur key secara lokal, halaman **AI Assistant** juga menyediakan kolom password untuk memasukkan Gemini API key saat aplikasi berjalan. Key tersebut hanya disimpan sementara di sesi browser/aplikasi dan tidak ditulis ke database atau file; sesi baru perlu memasukkannya kembali.

Jangan membagikan atau meng-commit `.env` maupun `.streamlit/secrets.toml`; keduanya masuk `.gitignore`.

## 3. Menjalankan aplikasi

Cara manual:

```powershell
streamlit run app.py
```

Buka `http://localhost:8501`. Untuk Expo, jalankan [start_edumind.bat](start_edumind.bat); script memeriksa dependency dan port MySQL, mencegah menjalankan instance Streamlit kedua, menunggu health endpoint, lalu membuka Chrome atau browser default. Tekan **F11** di Chrome untuk tampilan fullscreen. Aplikasi Streamlit dijalankan dari folder proyek, bukan `htdocs`; Apache hanya dibutuhkan untuk phpMyAdmin.

Jika halaman melaporkan MariaDB belum siap, pastikan MySQL XAMPP aktif, schema sudah diimpor, dan nilai `.env` cocok. Aplikasi tidak akan diam-diam beralih ke SQLite.

## 4. Fitur dan skenario Expo

- Buat akun baru atau masuk; password di-hash dengan bcrypt.
- Pilih **Coba Demo Expo** pada halaman masuk untuk mencoba tanpa registrasi. Akun expo dan catatan/tugas akun pribadi terisolasi satu sama lain; data demo dapat diisi ulang atau direset dari sidebar dengan konfirmasi.
- Dashboard menampilkan empat statistik dari MariaDB, rekomendasi berbasis tugas/kuis/riwayat (Gemini opsional), tiga tugas prioritas, materi terbaru, timer fokus, dan grafik aktivitas tujuh hari.
- Study Planner menyediakan CRUD, deadline, prioritas, status, dan indikator keterlambatan.
- Smart Notes menyediakan CRUD/pencarian, impor PDF hingga 10 MB/100 halaman, ekstraksi teks, dan ringkasan Gemini opsional.
- Kuis memiliki kategori **Python**, **Database**, dan **Artificial Intelligence**; soal dibaca dari tabel `quiz_questions`. Skor dan jawaban tersimpan setelah kuis selesai.
- Pomodoro menyediakan preset 25/5 dan 50/10, jeda/lanjut/reset, serta mencatat sesi fokus saat selesai. Tidak ada klaim notifikasi latar belakang.
- AI Study Assistant menyimpan histori chat per akun, mengalirkan jawaban Gemini secara bertahap, dan menyediakan aksi simpan jawaban ke Smart Notes. Tanpa key yang valid, chat dinonaktifkan dan aplikasi tidak membuat jawaban simulasi.
- Aksi "Buat kuis dari jawaban ini" membawa bahan jawaban ke halaman Kuis Interaktif. Pembuatan soal otomatis dari bahan bebas belum tersedia; halaman Kuis menampilkan bahan sebagai referensi.
- Demo dapat direset dari sidebar; hanya data yang ditandai demo di akun demo yang dihapus. Data akun personal dan data SQLite lama tidak dihapus.

## 5. Memindahkan data SQLite lama (opsional)

Versi sebelumnya menyimpan data dalam `edumind.db`. File itu tetap dibiarkan utuh. Setelah membuat akun dan menyiapkan `.env`, pindahkan record lama ke akun yang dipilih (script idempotent untuk file dan akun yang sama):

```powershell
python -m database.migrate_legacy_sqlite --email nama@kampus.ac.id
```

Gunakan `--source C:\path\ke\edumind.db` jika database berada di lokasi lain. Script menyalin tugas, catatan, percobaan kuis, sesi belajar, chat, serta log ke akun tersebut dan tidak menghapus database sumber. Sebelum migrasi, buat salinan cadangan file SQLite.

## 6. Pengujian

```powershell
python -m unittest discover -s tests -v
```

Tes unit memakai SQLite sementara sebagai test double untuk CRUD, demo scoping, agregasi, dan scoring; bukan koneksi XAMPP. Koneksi MySQL nyata harus diverifikasi setelah XAMPP aktif dan `.env` lokal dikonfigurasi. Untuk smoke check, buka `http://localhost:8501/_stcore/health` dan pastikan respons `ok`.

## Struktur

```text
app.py                         Streamlit UI, navigasi, autentikasi, dan fitur
database/db.py                 MariaDB access layer dengan user scoping
database/edumind_db.sql        Schema MariaDB untuk phpMyAdmin
database/migrate_legacy_sqlite.py  Migrasi idempotent dari edumind.db
services/ai_service.py         Integrasi Gemini API
services/pdf_service.py        Validasi dan ekstraksi teks PDF
services/quiz_service.py       Scoring kuis
data/quiz_questions.json       Seed bank soal (diimpor idempotent)
assets/styles.css              Tema EduMind
tests/test_core.py             Tes unit offline
start_edumind.bat              Pemeriksaan dependency dan startup expo
```
