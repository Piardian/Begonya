@echo off
chcp 65001 > nul
cd /d "C:\Users\piard\.gemini\antigravity\scratch\Begonya\macro_engine"
"C:\Users\piard\.gemini\antigravity\scratch\Begonya\.venv\Scripts\python.exe" daemon\wake_and_briefing.py --d1-close
