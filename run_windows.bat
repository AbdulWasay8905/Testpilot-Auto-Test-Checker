@echo off
title TestPilot - Test Case Generator and Executor
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (echo Install Python 3.10+ and tick Add Python to PATH.&pause&exit /b 1)
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m playwright install chromium
echo.
echo TestPilot is running at http://127.0.0.1:5000
python app.py
pause
