@echo off
cd /d "%~dp0"
if not exist venv\Scripts\activate.bat (
  echo Create the virtual environment and install requirements first.
  pause
  exit /b 1
)
call venv\Scripts\activate.bat
python -m uvicorn app:app --host 127.0.0.1 --port 8000
pause
