@echo off
setlocal
cd /d "%~dp0"

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
    echo Python 3.11 atau lebih baru tidak ditemukan pada PATH.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Membuat Python virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo Gagal membuat virtual environment.
        pause
        exit /b 1
    )
)
set "PYTHON=%CD%\.venv\Scripts\python.exe"

if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo File .env dibuat dari contoh. Periksa dan isi DB_PASSWORD bila diperlukan.
)

"%PYTHON%" -c "import streamlit, mysql.connector, bcrypt, pandas, plotly, pymupdf" >nul 2>nul
if errorlevel 1 (
    echo Memasang dependency EduMind...
    "%PYTHON%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Gagal memasang dependency. Periksa koneksi internet dan Python.
        pause
        exit /b 1
    )
)

"%PYTHON%" -c "import socket; socket.create_connection(('127.0.0.1', 3306), timeout=2).close()" >nul 2>nul
if errorlevel 1 (
    echo MySQL XAMPP belum aktif. Nyalakan MySQL di XAMPP Control Panel, lalu jalankan lagi.
    pause
    exit /b 1
)

curl.exe -fsS http://127.0.0.1:8501/_stcore/health >nul 2>nul
if errorlevel 1 (
    start "EduMind Streamlit" /B "%PYTHON%" -m streamlit run app.py --server.port 8501
    for /L %%i in (1,1,30) do (
        timeout /t 1 /nobreak >nul
        curl.exe -fsS http://127.0.0.1:8501/_stcore/health >nul 2>nul
        if not errorlevel 1 goto :ready
    )
    echo Streamlit tidak siap dalam 30 detik. Periksa error pada terminal.
    pause
    exit /b 1
)

:ready
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" (
    start "" "%ProgramFiles%\Google\Chrome\Application\chrome.exe" --new-window http://localhost:8501
) else if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" (
    start "" "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" --new-window http://localhost:8501
) else (
    start "" http://localhost:8501
)
echo EduMind berjalan di http://localhost:8501
endlocal
