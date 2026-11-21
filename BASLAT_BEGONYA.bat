@echo off
cd /d "C:\Users\piard\.gemini\antigravity\scratch\Begonya"
title Begonya ve ChecklistTrigger Otonom Sistemi
color 0a
echo ======================================================================
echo  BEGONYA VE CHECKLISTTRIGGER OTONOM SISTEMI CANLI BASLATILIYOR...
echo ======================================================================
"C:\Users\piard\AppData\Local\Programs\Python\Python312\python.exe" orchestrator\start_begonya.py
if /I not "%~1"=="--autostart" pause
