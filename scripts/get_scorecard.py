#!/usr/bin/env python3
"""
Begonya Kök Dizin Skor Kartı Çalıştırıcısı (Wrapper)
"""
import os
import sys

# smc_engine/scripts/get_scorecard.py dosyasını çağırır
script_path = os.path.join(os.path.dirname(__file__), "..", "smc_engine", "scripts", "get_scorecard.py")
if os.path.exists(script_path):
    with open(script_path, "r", encoding="utf-8") as f:
        code = f.read()
    exec(code, globals())
else:
    print(f"Hata: {script_path} bulunamadı.")
    sys.exit(1)
