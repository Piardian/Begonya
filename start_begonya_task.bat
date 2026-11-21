@echo off
chcp 65001 > nul
cd /d "%~dp0"
"C:\Users\piard\AppData\Local\Programs\Python\Python312\python.exe" orchestrator\start_begonya.py
