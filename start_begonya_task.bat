@echo off
chcp 65001 > nul
cd /d "%~dp0"
if not exist "%~dp0logs" mkdir "%~dp0logs"
"C:\Users\piard\.gemini\antigravity\scratch\Begonya\.venv\Scripts\python.exe" orchestrator\start_begonya.py >> "%~dp0logs\orchestrator.log" 2>&1
