import json

with open("smc_engine/data/active_outcomes.json", "r", encoding="utf-8") as f:
    data = json.load(f)

signals = data.get("signals", {})
now_ts = 1794918837000
t30_ms = now_ts - (30 * 24 * 3600 * 1000)

signals_30d = [s for s in signals.values() if (s.get("signalTimestamp") or 0) >= t30_ms or (s.get("entryTriggeredAt") or 0) >= t30_ms]
filled_30d = [s for s in signals_30d if s.get("entryTriggeredAt") is not None]
filled_30d.sort(key=lambda x: x.get("entryTriggeredAt", 0))

print("=== ESKİ SİSTEMLE BEGONYA SONUÇLARI ===")
orig_net_r = 0
for s in filled_30d:
    out = s.get("outcome")
    r = 0.0
    if out == "TP":
        r = s.get("targetR", 2.0)
    elif out == "SL":
        r = -1.0
    elif out == "BE":
        r = 0.0
    orig_net_r += r
    print(f"{s.get('symbol'):<8} {s.get('direction'):<5} -> {out:<4} ({r:+.2f}R) | MFE: {s.get('maximumFavorableExcursion', 0):.2f}R")

print(f"Eski Net R: {orig_net_r:+.2f}R\n")

print("=== YENİ KURALLARLA (1R %50 TP+BE, 2R %25 TP+Trailing, Cooldown) SİMÜLASYONU ===")
sim_trades = []
symbol_last_time = {}
cooldown_ms = 3 * 3600 * 1000

for s in filled_30d:
    sym = s.get("symbol")
    t_entry = s.get("entryTriggeredAt", 0)
    mfe = s.get("maximumFavorableExcursion", 0)
    target_r = s.get("targetR", 2.0)
    orig_out = s.get("outcome")
    
    # Check cooldown
    if sym in symbol_last_time and (t_entry - symbol_last_time[sym]) < cooldown_ms:
        print(f"[ENGELLENDİ - COOLDOWN] {sym} (Önceki işlemden 3 saat geçmedi, 2. veya 3. stop kurtarıldı!)")
        continue
    
    symbol_last_time[sym] = t_entry
    
    if orig_out == "TP":
        if mfe >= 2.0:
            trailing_stop_r = max(1.5, mfe - 0.5)
            sim_r = 0.50 * 1.0 + 0.25 * 2.0 + 0.25 * min(target_r, trailing_stop_r)
            sim_out = "TP (Trailing)"
        else:
            sim_r = target_r
            sim_out = "TP"
    elif mfe >= 2.0:
        trailing_stop_r = max(1.5, mfe - 0.5)
        sim_r = 0.50 * 1.0 + 0.25 * 2.0 + 0.25 * trailing_stop_r
        sim_out = "TP (Trailing)"
    elif mfe >= 1.0:
        sim_r = 0.50 * 1.0 # 50% TP + BE
        sim_out = "BE (+0.50R)"
    else:
        sim_r = -1.0
        sim_out = "SL"
        
    sim_trades.append((sym, s.get("direction"), sim_out, sim_r, mfe))
    print(f"{sym:<8} {s.get('direction'):<5} -> {sim_out:<15} ({sim_r:+.2f}R) | MFE: {mfe:.2f}R")

sim_net_r = sum(t[3] for t in sim_trades)
sim_wins = sum(1 for t in sim_trades if t[3] > 0)
sim_losses = sum(1 for t in sim_trades if t[3] < 0)
sim_wr = (sim_wins / len(sim_trades) * 100) if sim_trades else 0

print(f"\nYeni Net R: {sim_net_r:+.2f}R (Eski: {orig_net_r:+.2f}R)")
print(f"Yeni Win Rate: %{sim_wr:.1f} ({sim_wins} Kazanç, {sim_losses} Kayıp)")
