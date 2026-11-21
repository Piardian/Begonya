#!/usr/bin/env python3
"""
Begonya Gölge İşlem Karnesi (Shadow Scorecard Generator)
=========================================================
Begonya SMC Motoru için gölge işlem sonuçlarını (active_outcomes.json,
outcome-evidence.jsonl, macro-outcome-evidence.jsonl) analiz eder ve
net bir performans karnesi çıkarır.

Kullanım:
  python get_scorecard.py             # Son 30 günün karnesi (Varsayılan)
  python get_scorecard.py --days 7   # Son 7 gün
  python get_scorecard.py --all      # Tüm zamanlar (125+ sinyal)
  python get_scorecard.py --telegram # Telegram'a mesaj olarak gönderir
  python get_scorecard.py --json     # JSON formatında çıktı verir
"""

import os
import sys
import json
import argparse
import datetime
import urllib.request
import urllib.parse

if sys.stdout.encoding != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
if sys.stderr.encoding != 'utf-8':
    try:
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

def load_env():
    """Arar ve .env dosyasındaki değişkenleri os.environ'a yükler."""
    search_dirs = [
        os.path.join(os.path.dirname(__file__), ".."),
        os.path.join(os.path.dirname(__file__), "..", ".."),
        os.getcwd(),
        os.path.join(os.getcwd(), "smc_engine"),
    ]
    for d in search_dirs:
        env_file = os.path.join(d, ".env")
        if os.path.exists(env_file):
            try:
                with open(env_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            k = k.strip()
                            v = v.strip().strip('"').strip("'")
                            if k not in os.environ:
                                os.environ[k] = v
            except Exception:
                pass

def find_evidence_files():
    """Kayıt kütüklerinin yollarını bulur."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates_dirs = [
        os.path.join(script_dir, ".."),
        os.path.join(script_dir, "..", ".."),
        os.getcwd(),
        os.path.join(os.getcwd(), "smc_engine"),
        r"c:\Users\piard\.gemini\antigravity\scratch\Begonya\smc_engine",
        r"c:\Users\piard\.gemini\antigravity\scratch\Begonya",
    ]

    macro_path = None
    outcome_path = None
    active_path = None

    for d in candidates_dirs:
        m = os.path.join(d, "evidence", "outcomes", "macro-outcome-evidence.jsonl")
        o = os.path.join(d, "evidence", "outcomes", "outcome-evidence.jsonl")
        a = os.path.join(d, "data", "active_outcomes.json")

        if not macro_path and os.path.exists(m) and os.path.getsize(m) > 0:
            macro_path = os.path.abspath(m)
        if not outcome_path and os.path.exists(o) and os.path.getsize(o) > 0:
            outcome_path = os.path.abspath(o)
        if not active_path and os.path.exists(a) and os.path.getsize(a) > 0:
            active_path = os.path.abspath(a)

    return macro_path, outcome_path, active_path

def parse_iso_datetime(dt_str):
    if not dt_str:
        return None
    try:
        # 2026-10-03T17:15:51.692Z
        dt_clean = dt_str.replace("Z", "+00:00")
        return datetime.datetime.fromisoformat(dt_clean)
    except Exception:
        return None

def classify_asset_class(symbol):
    sym = symbol.upper()
    if sym in ["XAUUSD", "XAGUSD", "GOLD", "SILVER", "BRENT", "WTI"]:
        return "COMMODITY"
    crypto_bases = ["BTC", "ETH", "SOL", "LTC", "XRP", "ADA", "DOGE", "AVAX", "LINK", "UNI", "ARB", "OP", "NEAR", "SUI", "PEPE", "WIF", "FET", "IO", "SEI", "WLD", "SAND"]
    for c in crypto_bases:
        if sym.startswith(c) and (sym.endswith("USD") or sym.endswith("USDT")):
            return "CRYPTO"
    return "FOREX"

def analyze_records(records, days=None):
    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = None
    if days is not None:
        cutoff = now - datetime.timedelta(days=days)

    filtered = []
    for r in records:
        dt = parse_iso_datetime(r.get("recordedAt") or r.get("signalGeneratedAt") or r.get("exitOccurredAt"))
        if cutoff and dt and dt < cutoff:
            continue
        filtered.append(r)

    total_candidates = len(filtered)
    outcomes = {"TP": 0, "SL": 0, "BE": 0, "EXPIRED": 0, "CANCELLED": 0, "UNKNOWN": 0}
    r_realized_gross_win = 0.0
    r_realized_gross_loss = 0.0
    r_realized_net = 0.0
    r_realized_net_with_costs = 0.0

    by_symbol = {}
    by_asset = {"FOREX": {"tp": 0, "sl": 0, "be": 0, "exp": 0, "net_r": 0.0},
                "CRYPTO": {"tp": 0, "sl": 0, "be": 0, "exp": 0, "net_r": 0.0},
                "COMMODITY": {"tp": 0, "sl": 0, "be": 0, "exp": 0, "net_r": 0.0}}
    by_direction = {"long": {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0},
                    "short": {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0}}
    by_poi = {"OB": {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0},
              "FVG": {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0}}
    by_macro = {"MACRO_APPROVED": {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0},
                "MACRO_BLOCKED": {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0}}

    for r in filtered:
        outcome = r.get("outcome", "UNKNOWN")
        if outcome not in outcomes:
            outcomes[outcome] = 0
        outcomes[outcome] += 1

        symbol = r.get("symbol", "UNKNOWN").upper()
        asset_class = classify_asset_class(symbol)
        direction = r.get("direction", "long").lower()
        poi = r.get("poiType", "OB").upper()
        macro_cohort = r.get("macroGatingCohort", "MACRO_BLOCKED")

        rr = float(r.get("realizedR") or 0.0)
        net_rr = float(r.get("netRealizedR") if r.get("netRealizedR") is not None else rr)

        if outcome in ["TP", "SL", "BE"]:
            r_realized_net += rr
            r_realized_net_with_costs += net_rr
            if rr > 0:
                r_realized_gross_win += rr
            else:
                r_realized_gross_loss += abs(rr)

        # Symbol stats
        if symbol not in by_symbol:
            by_symbol[symbol] = {"total": 0, "fill": 0, "tp": 0, "sl": 0, "be": 0, "exp": 0, "net_r": 0.0}
        by_symbol[symbol]["total"] += 1
        if outcome in ["TP", "SL", "BE"]:
            by_symbol[symbol]["fill"] += 1
            by_symbol[symbol]["net_r"] += rr
            if outcome == "TP": by_symbol[symbol]["tp"] += 1
            elif outcome == "SL": by_symbol[symbol]["sl"] += 1
            elif outcome == "BE": by_symbol[symbol]["be"] += 1
        elif outcome == "EXPIRED":
            by_symbol[symbol]["exp"] += 1

        # Asset class
        if outcome == "TP": by_asset[asset_class]["tp"] += 1
        elif outcome == "SL": by_asset[asset_class]["sl"] += 1
        elif outcome == "BE": by_asset[asset_class]["be"] += 1
        elif outcome == "EXPIRED": by_asset[asset_class]["exp"] += 1
        if outcome in ["TP", "SL", "BE"]:
            by_asset[asset_class]["net_r"] += rr

        # Direction
        if direction in by_direction and outcome in ["TP", "SL", "BE"]:
            if outcome == "TP": by_direction[direction]["tp"] += 1
            elif outcome == "SL": by_direction[direction]["sl"] += 1
            elif outcome == "BE": by_direction[direction]["be"] += 1
            by_direction[direction]["net_r"] += rr

        # POI
        if poi in by_poi and outcome in ["TP", "SL", "BE"]:
            if outcome == "TP": by_poi[poi]["tp"] += 1
            elif outcome == "SL": by_poi[poi]["sl"] += 1
            elif outcome == "BE": by_poi[poi]["be"] += 1
            by_poi[poi]["net_r"] += rr

        # Macro Cohort
        if macro_cohort in by_macro and outcome in ["TP", "SL", "BE"]:
            if outcome == "TP": by_macro[macro_cohort]["tp"] += 1
            elif outcome == "SL": by_macro[macro_cohort]["sl"] += 1
            elif outcome == "BE": by_macro[macro_cohort]["be"] += 1
            by_macro[macro_cohort]["net_r"] += rr

    filled_trades = outcomes["TP"] + outcomes["SL"] + outcomes["BE"]
    fill_rate = (filled_trades / total_candidates * 100) if total_candidates > 0 else 0.0

    decisive_trades = outcomes["TP"] + outcomes["SL"]
    win_rate_strict = (outcomes["TP"] / decisive_trades * 100) if decisive_trades > 0 else 0.0
    win_rate_extended = ((outcomes["TP"] + outcomes["BE"]) / filled_trades * 100) if filled_trades > 0 else 0.0

    profit_factor = (r_realized_gross_win / r_realized_gross_loss) if r_realized_gross_loss > 0 else (99.0 if r_realized_gross_win > 0 else 0.0)

    return {
        "period": f"Son {days} Gün" if days else "Tüm Zamanlar",
        "total_candidates": total_candidates,
        "filled_trades": filled_trades,
        "fill_rate_pct": round(fill_rate, 1),
        "outcomes": outcomes,
        "win_rate_strict_pct": round(win_rate_strict, 1),
        "win_rate_extended_pct": round(win_rate_extended, 1),
        "gross_win_r": round(r_realized_gross_win, 2),
        "gross_loss_r": round(r_realized_gross_loss, 2),
        "net_r": round(r_realized_net, 2),
        "net_r_with_costs": round(r_realized_net_with_costs, 2),
        "profit_factor": round(profit_factor, 2),
        "by_asset": by_asset,
        "by_direction": by_direction,
        "by_poi": by_poi,
        "by_macro": by_macro,
        "by_symbol": by_symbol
    }

def format_telegram_message(stats):
    p = stats["period"]
    o = stats["outcomes"]
    nr = stats["net_r"]
    r_emoji = "🟢" if nr > 0 else ("🔴" if nr < 0 else "⚪")

    msg = f"<b>🌺 BEGONYA GÖLGE İŞLEM KARNESİ ({p})</b>\n"
    msg += f"<i>Otonom SMC & Makro Motoru İcra Raporu</i>\n"
    msg += "━━━━━━━━━━━━━━━━━━━━━\n"
    msg += f"📊 <b>Toplam Sinyal:</b> {stats['total_candidates']}\n"
    msg += f"⚡ <b>İşleme Giren (Fill):</b> {stats['filled_trades']} (%%{stats['fill_rate_pct']})\n"
    msg += f"⏳ <b>Zaman Aşımı (Expired):</b> {o.get('EXPIRED', 0)}\n\n"

    msg += f"🎯 <b>TP (Kâr Al):</b> {o.get('TP', 0)}\n"
    msg += f"🛡️ <b>BE (Başa Baş):</b> {o.get('BE', 0)}\n"
    msg += f"🛑 <b>SL (Zarar Durdur):</b> {o.get('SL', 0)}\n"
    msg += f"📈 <b>Kazanma Oranı (WinRate):</b> %{stats['win_rate_extended_pct']} (TP+BE) | %{stats['win_rate_strict_pct']} (Salt TP)\n\n"

    msg += f"{r_emoji} <b>Net Realized Getiri:</b> <b>{'+' if nr > 0 else ''}{nr} R</b>\n"
    msg += f"💰 <b>Brüt Kâr:</b> +{stats['gross_win_r']} R | <b>Brüt Zarar:</b> -{stats['gross_loss_r']} R\n"
    msg += f"⚖️ <b>Profit Factor:</b> {stats['profit_factor']}\n"
    msg += "━━━━━━━━━━━━━━━━━━━━━\n"

    # Asset class
    msg += "<b>🏛️ Varlık Sınıfı Dağılımı:</b>\n"
    for asset, data in stats["by_asset"].items():
        anr = round(data['net_r'], 2)
        msg += f" • <b>{asset}:</b> {data['tp']} TP, {data['sl']} SL, {data['be']} BE | <b>{'+' if anr > 0 else ''}{anr} R</b>\n"

    # Top symbols
    sorted_syms = sorted(stats["by_symbol"].items(), key=lambda x: x[1]["net_r"], reverse=True)
    winners = [f"{s} ({'+' if d['net_r']>0 else ''}{round(d['net_r'],1)}R)" for s, d in sorted_syms if d['net_r'] > 0][:4]
    losers = [f"{s} ({round(d['net_r'],1)}R)" for s, d in reversed(sorted_syms) if d['net_r'] < 0][:4]

    msg += "\n<b>🏆 En Çok Kazandıranlar:</b>\n"
    msg += f" {', '.join(winners) if winners else 'Henüz kâr yazan yok'}\n"
    msg += "<b>⚠️ En Çok Kaybettirenler:</b>\n"
    msg += f" {', '.join(losers) if losers else 'Stop yok'}\n"
    msg += "━━━━━━━━━━━━━━━━━━━━━\n"
    msg += f"⏱️ <i>Rapor Üretildi: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} TSİ</i>"
    return msg

def format_markdown_table(stats):
    p = stats["period"]
    o = stats["outcomes"]
    nr = stats["net_r"]
    sign = "+" if nr > 0 else ""

    md = f"""# 🌺 Begonya Gölge İşlem Karnesi ({p})

### 📌 Genel Performans Özeti
| Metrik | Değer |
| :--- | :---: |
| **Toplam Taranan Sinyal** | **{stats['total_candidates']}** |
| **Tetiklenen / İşleme Giren** | **{stats['filled_trades']}** (%{stats['fill_rate_pct']} Dolum) |
| **Zaman Aşımı / Pas (`EXPIRED`)** | **{o.get('EXPIRED', 0)}** |
| **Tam Kâr Al (`TP`)** | **{o.get('TP', 0)}** |
| **Başa Baş Koruma (`BE`)** | **{o.get('BE', 0)}** |
| **Zarar Durdur (`SL`)** | **{o.get('SL', 0)}** |
| **Kazanma Oranı (TP + BE)** | **%{stats['win_rate_extended_pct']}** |
| **Salt Win Rate (TP / (TP+SL))** | **%{stats['win_rate_strict_pct']}** |
| **Brüt Kâr (TP'lerden)** | **+{stats['gross_win_r']} R** |
| **Brüt Zarar (SL'lerden)** | **-{stats['gross_loss_r']} R** |
| **Net Realized Getiri** | **{sign}{nr} R** (Maliyetli: {stats['net_r_with_costs']} R) |
| **Profit Factor** | **{stats['profit_factor']}** |

---

### 🏛️ Varlık Sınıfı Kırılımı
| Sınıf | İşlem (Fill) | TP | BE | SL | Expired | Net Getiri (R) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **FOREX** | {stats['by_asset']['FOREX']['tp'] + stats['by_asset']['FOREX']['sl'] + stats['by_asset']['FOREX']['be']} | {stats['by_asset']['FOREX']['tp']} | {stats['by_asset']['FOREX']['be']} | {stats['by_asset']['FOREX']['sl']} | {stats['by_asset']['FOREX']['exp']} | **{'+' if stats['by_asset']['FOREX']['net_r'] > 0 else ''}{round(stats['by_asset']['FOREX']['net_r'], 2)} R** |
| **CRYPTO** | {stats['by_asset']['CRYPTO']['tp'] + stats['by_asset']['CRYPTO']['sl'] + stats['by_asset']['CRYPTO']['be']} | {stats['by_asset']['CRYPTO']['tp']} | {stats['by_asset']['CRYPTO']['be']} | {stats['by_asset']['CRYPTO']['sl']} | {stats['by_asset']['CRYPTO']['exp']} | **{'+' if stats['by_asset']['CRYPTO']['net_r'] > 0 else ''}{round(stats['by_asset']['CRYPTO']['net_r'], 2)} R** |
| **COMMODITY (Altın)** | {stats['by_asset']['COMMODITY']['tp'] + stats['by_asset']['COMMODITY']['sl'] + stats['by_asset']['COMMODITY']['be']} | {stats['by_asset']['COMMODITY']['tp']} | {stats['by_asset']['COMMODITY']['be']} | {stats['by_asset']['COMMODITY']['sl']} | {stats['by_asset']['COMMODITY']['exp']} | **{'+' if stats['by_asset']['COMMODITY']['net_r'] > 0 else ''}{round(stats['by_asset']['COMMODITY']['net_r'], 2)} R** |

---

### 🏆 Öne Çıkan Sembol Performansları
"""
    sorted_syms = sorted([item for item in stats["by_symbol"].items() if item[1]["fill"] > 0], 
                         key=lambda x: x[1]["net_r"], reverse=True)
    
    md += "| Sembol | İşlem Sayısı | TP | BE | SL | Expired | Net R |\n| :--- | :---: | :---: | :---: | :---: | :---: | :---: |\n"
    for sym, d in sorted_syms:
        r_str = f"{'+' if d['net_r'] > 0 else ''}{round(d['net_r'], 2)} R"
        md += f"| **{sym}** | {d['fill']} | {d['tp']} | {d['be']} | {d['sl']} | {d['exp']} | **{r_str}** |\n"

    return md

def send_telegram_alert(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[Telegram] UYARI: TELEGRAM_BOT_TOKEN veya TELEGRAM_CHAT_ID bulunamadı.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode())
            if data.get("ok"):
                print("[Telegram] ✅ Karne mesajı Telegram'a başarıyla iletildi.")
                return True
            else:
                print(f"[Telegram] ⚠️ Telegram API hatası: {data}")
                return False
    except Exception as e:
        print(f"[Telegram] ❌ Mesaj gönderilemedi: {e}")
        return False

def main():
    load_env()
    parser = argparse.ArgumentParser(description="Begonya Gölge İşlem Karnesi")
    parser.add_argument("--days", type=int, default=30, help="Kaç günlük veri filtrelensin (varsayılan: 30)")
    parser.add_argument("--all", action="store_true", help="Tüm zamanları kapsasın")
    parser.add_argument("--telegram", action="store_true", help="Karneni Telegram'a mesaj olarak ilet")
    parser.add_argument("--json", action="store_true", help="JSON formatında çıktı")
    args = parser.parse_args()

    macro_path, outcome_path, active_path = find_evidence_files()

    if not macro_path and not outcome_path:
        print("[HATA] Kanıt kütükleri (macro-outcome-evidence.jsonl veya outcome-evidence.jsonl) bulunamadı.")
        sys.exit(1)

    records = []
    # Öncelikli olarak zengin veri içeren macro-outcome-evidence.jsonl oku
    target_path = macro_path if macro_path else outcome_path
    with open(target_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except Exception:
                    pass

    days = None if args.all else args.days
    stats = analyze_records(records, days=days)

    if args.json:
        print(json.dumps(stats, indent=2, ensure_ascii=False))
    else:
        print(format_markdown_table(stats))

    if args.telegram:
        tg_text = format_telegram_message(stats)
        send_telegram_alert(tg_text)

if __name__ == "__main__":
    main()
