import json
from datetime import datetime, timezone

with open("smc_engine/data/active_outcomes.json", "r", encoding="utf-8") as f:
    data = json.load(f)

signals = data.get("signals", {})
print(f"Total signals: {len(signals)}")

filled = [s for s in signals.values() if s.get("entryTriggeredAt") is not None]
filled.sort(key=lambda x: x.get("entryTriggeredAt", 0))

print("\n=== BEGONYA FILLED TRADES DETAILED BREAKDOWN ===")
for idx, s in enumerate(filled[-20:], 1):
    sym = s.get("symbol")
    direction = s.get("direction")
    entry_dt = datetime.fromtimestamp(s["entryTriggeredAt"]/1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
    outcome = s.get("outcome")
    mfe = s.get("maximumFavorableExcursion", 0)
    mae = s.get("maximumAdverseExcursion", 0)
    macro = s.get("macroSnapshot") or {}
    macro_action = macro.get("macroAction", "N/A")
    macro_bias = macro.get("macroBias", "N/A")
    score = macro.get("begonyaScore", "N/A")
    cohort = s.get("macroGatingCohort", "N/A")
    planned_r = s.get("targetR", 2.0)
    print(f"{idx:02d}. [{entry_dt} UTC] {sym:<8} {direction:<5} -> {outcome:<4} | MFE: {mfe:4.2f}R | MAE: {mae:4.2f}R | PlannedR: {planned_r:4.2f}R | Macro: {macro_action} ({cohort}) | BegonyaScore: {score}")
