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

TRT_TZ = datetime.timezone(datetime.timedelta(hours=3))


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
    user_shadow_path = None

    for d in candidates_dirs:
        m = os.path.join(d, "evidence", "outcomes", "macro-outcome-evidence.jsonl")
        o = os.path.join(d, "evidence", "outcomes", "outcome-evidence.jsonl")
        a = os.path.join(d, "data", "active_outcomes.json")
        u = os.path.join(d, "data", "user_shadow_portfolio.json")

        if not macro_path and os.path.exists(m) and os.path.getsize(m) > 0:
            macro_path = os.path.abspath(m)
        if not outcome_path and os.path.exists(o) and os.path.getsize(o) > 0:
            outcome_path = os.path.abspath(o)
        if not active_path and os.path.exists(a) and os.path.getsize(a) > 0:
            active_path = os.path.abspath(a)
        if not user_shadow_path and os.path.exists(u) and os.path.getsize(u) > 0:
            user_shadow_path = os.path.abspath(u)

    return macro_path, outcome_path, active_path, user_shadow_path


def _load_delivered_signal_ids(user_shadow_path):
    """Telegram'a gercekten iletilen sinyal kimliklerini toplar (15M karti veya 1M ENTRY_SENT)."""
    if not user_shadow_path:
        return set()
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(user_shadow_path)))
    delivered = set()
    tg_path = os.path.join(base_dir, "telemetry", "telegram.jsonl")
    if os.path.exists(tg_path):
        try:
            with open(tg_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if rec.get("success") and rec.get("signalId"):
                        delivered.add(rec["signalId"])
        except Exception:
            pass
    m1_path = os.path.join(base_dir, "evidence", "m1_confirmation_outcomes.jsonl")
    if os.path.exists(m1_path):
        try:
            with open(m1_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if rec.get("event") == "ENTRY_SENT" and rec.get("signalId"):
                        delivered.add(rec["signalId"])
        except Exception:
            pass
    return delivered


def _ms_to_trt_month(ms_val):
    if ms_val is None:
        return ""
    try:
        return datetime.datetime.fromtimestamp(float(ms_val) / 1000.0, tz=TRT_TZ).strftime("%Y-%m")
    except Exception:
        return ""


def _dt_to_trt_month(dt_str):
    dt = parse_iso_datetime(dt_str)
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(TRT_TZ).strftime("%Y-%m")


def analyze_user_shadow(user_shadow_path, target_month=None):
    """Kullanici Golge Portfoyu (yalnizca Telegram'a iletilen sinyaller + arka plan ayirimi)."""
    if target_month is None:
        target_month = datetime.datetime.now(TRT_TZ).strftime("%Y-%m")
    empty = {
        "month": target_month,
        "initial_capital": 10000.0,
        "active_watches": 0,
        "open_positions": 0,
        "month_closed": 0,
        "month_tp": 0,
        "month_sl": 0,
        "month_win_rate": 0.0,
        "month_net_r": 0.0,
        "month_net_pnl": 0.0,
        "all_closed": 0,
        "all_tp": 0,
        "all_sl": 0,
        "all_win_rate": 0.0,
        "all_net_r": 0.0,
        "all_net_pnl": 0.0,
        "current_balance": 10000.0,
        "unnotified_month_closed": 0,
        "unnotified_all_closed": 0,
    }
    if not user_shadow_path or not os.path.exists(user_shadow_path):
        return empty
    try:
        with open(user_shadow_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return empty

    delivered_ids = _load_delivered_signal_ids(user_shadow_path)
    init_cap = float((data.get("accountConfig") or {}).get("initialCapitalUsd", 10000.0))
    signals_dict = data.get("signals") or {}
    active_watches = open_pos = 0
    m_tp = m_sl = a_tp = a_sl = 0
    m_r = m_usd = a_r = a_usd = 0.0
    un_m_closed = un_a_closed = 0

    for sig_id, entry in signals_dict.items():
        snap = entry.get("snapshot") or {}
        phase = snap.get("phase")
        was_delivered = (not delivered_ids) or (sig_id in delivered_ids)
        if not was_delivered:
            if phase == "CLOSED":
                un_a_closed += 1
                m_key = _ms_to_trt_month(snap.get("exitTimestamp") or snap.get("entryTimestamp") or entry.get("signalTimestamp"))
                if m_key == target_month:
                    un_m_closed += 1
            continue
        if phase in ("ARMED_WAITING_TOUCH", "MONITORING_1M_CHOCH", "FIB_50_LIMIT_ARMED"):
            active_watches += 1
        elif phase == "OPEN":
            open_pos += 1
        elif phase == "CLOSED":
            rr = float(snap.get("realizedR") or 0.0)
            usd = float(snap.get("realizedPnlUsd") or 0.0)
            outcome = snap.get("outcome")
            is_tp = outcome in ("TP1_BE", "TP2_TRAILED") or rr > 0
            a_r += rr
            a_usd += usd
            if is_tp:
                a_tp += 1
            else:
                a_sl += 1
            m_key = _ms_to_trt_month(snap.get("exitTimestamp") or snap.get("entryTimestamp") or entry.get("signalTimestamp"))
            if m_key == target_month:
                m_r += rr
                m_usd += usd
                if is_tp:
                    m_tp += 1
                else:
                    m_sl += 1

    m_closed = m_tp + m_sl
    a_closed = a_tp + a_sl
    return {
        "month": target_month,
        "initial_capital": init_cap,
        "active_watches": active_watches,
        "open_positions": open_pos,
        "month_closed": m_closed,
        "month_tp": m_tp,
        "month_sl": m_sl,
        "month_win_rate": round((m_tp / m_closed * 100.0), 1) if m_closed > 0 else 0.0,
        "month_net_r": round(m_r, 2),
        "month_net_pnl": round(m_usd, 2),
        "all_closed": a_closed,
        "all_tp": a_tp,
        "all_sl": a_sl,
        "all_win_rate": round((a_tp / a_closed * 100.0), 1) if a_closed > 0 else 0.0,
        "all_net_r": round(a_r, 2),
        "all_net_pnl": round(a_usd, 2),
        "current_balance": round(init_cap + a_usd, 2),
        "unnotified_month_closed": un_m_closed,
        "unnotified_all_closed": un_a_closed,
    }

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

_UNSET = object()


def analyze_records(records, days=None, target_month=_UNSET):
    now = datetime.datetime.now(TRT_TZ)
    cutoff = None
    if days is not None:
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
        target_month = None
    elif target_month is _UNSET:
        target_month = now.strftime("%Y-%m")

    filtered = []
    for r in records:
        ts_raw = r.get("exitOccurredAt") or r.get("recordedAt") or r.get("signalGeneratedAt")
        if days is not None:
            dt = parse_iso_datetime(ts_raw)
            if cutoff and dt and dt < cutoff:
                continue
        elif target_month is not None:
            if _dt_to_trt_month(ts_raw) != target_month:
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
        if r.get("netRealizedR") is not None and float(r.get("netRealizedR")) != rr:
            net_rr = float(r.get("netRealizedR"))
        else:
            _pragma_root = r"C:\Users\piard\Desktop\PragmaProject"
            if _pragma_root not in sys.path:
                sys.path.insert(0, _pragma_root)
            try:
                from pragma.net_cost_model import estimate_trade_cost_r
                _cost = estimate_trade_cost_r(symbol=symbol).total_cost_r if outcome in ["TP", "SL", "BE"] else 0.0
            except Exception:
                _cost = (0.10 if asset_class == "CRYPTO" else (0.17 if asset_class == "COMMODITY" else 0.12)) if outcome in ["TP", "SL", "BE"] else 0.0
            net_rr = rr - _cost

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

    if days is not None:
        period_lbl = f"Son {days} Gün"
    elif target_month is not None:
        period_lbl = f"{target_month} (Ayın 1'inden Bugüne)"
    else:
        period_lbl = "Tüm Zamanlar"

    return {
        "period": period_lbl,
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

def format_telegram_message(stats, all_stats=None, user_stats=None):
    p = stats["period"]
    o = stats["outcomes"]
    nr = stats["net_r"]
    bm = stats.get("by_macro") or {}
    ma = bm.get("MACRO_APPROVED") or {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0}
    mb = bm.get("MACRO_BLOCKED") or {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0}
    ma_fill = ma["tp"] + ma["sl"] + ma["be"]
    mb_fill = mb["tp"] + mb["sl"] + mb["be"]

    msg = f"<b>BEGONYA KLASIK - PERFORMANS KARNESI ({p})</b>\n"
    msg += "<i>Kullanici Giris Portfoyu + Shadow Golge Motoru</i>\n"
    msg += "---------------------\n"

    if user_stats is not None:
        u = user_stats
        m_sign = "+" if u["month_net_r"] > 0 else ""
        a_sign = "+" if u["all_net_r"] > 0 else ""
        msg += "<b>1. KULLANICI KARNESI (Telegram Ile Iletilenler):</b>\n"
        msg += f"<b>Bu Ay ({u['month']} | 1'inden Bugune):</b>\n"
        msg += f" - TP: {u['month_tp']} | SL: {u['month_sl']} | Win: %{u['month_win_rate']} ({u['month_closed']} islem)\n"
        msg += f" - Aylik Net: <b>{m_sign}{u['month_net_r']} R</b> ({'+' if u['month_net_pnl'] >= 0 else '-'}${abs(u['month_net_pnl']):.2f})\n"
        if u.get("unnotified_month_closed", 0) > 0:
            msg += f" - Not: 15M karti gizlenen / 1M teyidi gelmeyen {u['unnotified_month_closed']} ic takip haric tutuldu\n"
        msg += "<b>Genel Toplam (Tum Zamanlar):</b>\n"
        msg += f" - Genel TP: {u['all_tp']} | Genel SL: {u['all_sl']} | Win: %{u['all_win_rate']} ({u['all_closed']} islem)\n"
        msg += f" - Genel Net: <b>{a_sign}{u['all_net_r']} R</b> ({'+' if u['all_net_pnl'] >= 0 else '-'}${abs(u['all_net_pnl']):.2f} | Kasa: ${u['current_balance']:,.2f})\n"
        msg += f" - Acik: {u['open_positions']} | Izlenen Kurulum: {u['active_watches']}\n"
        msg += "---------------------\n"

    msg += "<b>2. SHADOW GOLGE MOTORU (Arka Plan Simulasyon):</b>\n"
    msg += f"<b>Bu Donem ({p}):</b>\n"
    msg += f" - Makro Onayli: {ma_fill} Fill ({ma['tp']} TP / {ma['be']} BE / {ma['sl']} SL | {'+' if ma['net_r'] > 0 else ''}{round(ma['net_r'], 2)} R)\n"
    msg += f" - Makro Engelli (Shadow Test): {mb_fill} Fill ({mb['tp']} TP / {mb['be']} BE / {mb['sl']} SL | {'+' if mb['net_r'] > 0 else ''}{round(mb['net_r'], 2)} R)\n"
    msg += f" - Toplam Aday: {stats['total_candidates']} | Toplam Fill: {stats['filled_trades']} (%{stats['fill_rate_pct']}) | Exp: {o.get('EXPIRED', 0)}\n"
    msg += f" - Kazanma (TP+BE / Salt): %{stats['win_rate_extended_pct']} | %{stats['win_rate_strict_pct']}\n"
    msg += f" - Donem Net R: <b>{'+' if nr > 0 else ''}{nr} R</b> (Maliyetli: {'+' if stats['net_r_with_costs'] > 0 else ''}{stats['net_r_with_costs']} R)\n"

    if all_stats is not None:
        ao = all_stats["outcomes"]
        anr = all_stats["net_r"]
        abm = all_stats.get("by_macro") or {}
        ama = abm.get("MACRO_APPROVED") or {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0}
        amb = abm.get("MACRO_BLOCKED") or {"tp": 0, "sl": 0, "be": 0, "net_r": 0.0}
        ama_fill = ama["tp"] + ama["sl"] + ama["be"]
        amb_fill = amb["tp"] + amb["sl"] + amb["be"]
        msg += "\n<b>Shadow Genel Toplam (Tum Zamanlar):</b>\n"
        msg += f" - Aday: {all_stats['total_candidates']} | Fill: {all_stats['filled_trades']} (Onayli: {ama_fill} / Engelli: {amb_fill})\n"
        msg += f" - Genel TP: {ao.get('TP', 0)} | BE: {ao.get('BE', 0)} | SL: {ao.get('SL', 0)} | Win: %{all_stats['win_rate_strict_pct']}\n"
        msg += f" - Genel Net R: <b>{'+' if anr > 0 else ''}{anr} R</b> (PF: {all_stats['profit_factor']})\n"

    msg += "---------------------\n"
    msg += f"<b>Varlik Sinifi ({p}):</b>\n"
    for asset, data in stats["by_asset"].items():
        anr_a = round(data['net_r'], 2)
        msg += f" - <b>{asset}:</b> {data['tp']} TP, {data['sl']} SL, {data['be']} BE | <b>{'+' if anr_a > 0 else ''}{anr_a} R</b>\n"

    sorted_syms = sorted(stats["by_symbol"].items(), key=lambda x: x[1]["net_r"], reverse=True)
    winners = [f"{s} ({'+' if d['net_r']>0 else ''}{round(d['net_r'],1)}R)" for s, d in sorted_syms if d['net_r'] > 0][:4]
    losers = [f"{s} ({round(d['net_r'],1)}R)" for s, d in reversed(sorted_syms) if d['net_r'] < 0][:4]

    msg += "\n<b>Kazandiranlar:</b>\n"
    msg += f" {', '.join(winners) if winners else 'Henuz kar yazan yok'}\n"
    msg += "<b>Kaybettirenler:</b>\n"
    msg += f" {', '.join(losers) if losers else 'Stop yok'}\n"
    msg += "---------------------\n"
    msg += f"<i>Rapor Uretildi: {datetime.datetime.now(TRT_TZ).strftime('%Y-%m-%d %H:%M:%S')} TSI</i>"
    return msg

def format_markdown_table(stats):
    p = stats["period"]
    o = stats["outcomes"]
    nr = stats["net_r"]
    sign = "+" if nr > 0 else ""

    md = f"""# Begonya Golge Islem Karnesi ({p})

### Genel Performans Ozeti
| Metrik | Deger |
| :--- | :---: |
| **Toplam Taranan Sinyal** | **{stats['total_candidates']}** |
| **Tetiklenen / Isleme Giren** | **{stats['filled_trades']}** (%{stats['fill_rate_pct']} Dolum) |
| **Zaman Asimi / Pas (`EXPIRED`)** | **{o.get('EXPIRED', 0)}** |
| **Tam Kar Al (`TP`)** | **{o.get('TP', 0)}** |
| **Basa Bas Koruma (`BE`)** | **{o.get('BE', 0)}** |
| **Zarar Durdur (`SL`)** | **{o.get('SL', 0)}** |
| **Kazanma Orani (TP + BE)** | **%{stats['win_rate_extended_pct']}** |
| **Salt Win Rate (TP / (TP+SL))** | **%{stats['win_rate_strict_pct']}** |
| **Brut Kar (TP'lerden)** | **+{stats['gross_win_r']} R** |
| **Brut Zarar (SL'lerden)** | **-{stats['gross_loss_r']} R** |
| **Net Realized Getiri** | **{sign}{nr} R** (Maliyetli: {stats['net_r_with_costs']} R) |
| **Profit Factor** | **{stats['profit_factor']}** |

---

### Varlik Sinifi Kirilimi
| Sinif | Islem (Fill) | TP | BE | SL | Expired | Net Getiri (R) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **FOREX** | {stats['by_asset']['FOREX']['tp'] + stats['by_asset']['FOREX']['sl'] + stats['by_asset']['FOREX']['be']} | {stats['by_asset']['FOREX']['tp']} | {stats['by_asset']['FOREX']['be']} | {stats['by_asset']['FOREX']['sl']} | {stats['by_asset']['FOREX']['exp']} | **{'+' if stats['by_asset']['FOREX']['net_r'] > 0 else ''}{round(stats['by_asset']['FOREX']['net_r'], 2)} R** |
| **CRYPTO** | {stats['by_asset']['CRYPTO']['tp'] + stats['by_asset']['CRYPTO']['sl'] + stats['by_asset']['CRYPTO']['be']} | {stats['by_asset']['CRYPTO']['tp']} | {stats['by_asset']['CRYPTO']['be']} | {stats['by_asset']['CRYPTO']['sl']} | {stats['by_asset']['CRYPTO']['exp']} | **{'+' if stats['by_asset']['CRYPTO']['net_r'] > 0 else ''}{round(stats['by_asset']['CRYPTO']['net_r'], 2)} R** |
| **COMMODITY (Altin)** | {stats['by_asset']['COMMODITY']['tp'] + stats['by_asset']['COMMODITY']['sl'] + stats['by_asset']['COMMODITY']['be']} | {stats['by_asset']['COMMODITY']['tp']} | {stats['by_asset']['COMMODITY']['be']} | {stats['by_asset']['COMMODITY']['sl']} | {stats['by_asset']['COMMODITY']['exp']} | **{'+' if stats['by_asset']['COMMODITY']['net_r'] > 0 else ''}{round(stats['by_asset']['COMMODITY']['net_r'], 2)} R** |

---

### One Cikan Sembol Performanslari
"""
    sorted_syms = sorted([item for item in stats["by_symbol"].items() if item[1]["fill"] > 0], 
                         key=lambda x: x[1]["net_r"], reverse=True)
    
    md += "| Sembol | Islem Sayisi | TP | BE | SL | Expired | Net R |\n| :--- | :---: | :---: | :---: | :---: | :---: | :---: |\n"
    for sym, d in sorted_syms:
        r_str = f"{'+' if d['net_r'] > 0 else ''}{round(d['net_r'], 2)} R"
        md += f"| **{sym}** | {d['fill']} | {d['tp']} | {d['be']} | {d['sl']} | {d['exp']} | **{r_str}** |\n"

    return md

def send_telegram_alert(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[Telegram] UYARI: TELEGRAM_BOT_TOKEN veya TELEGRAM_CHAT_ID bulunamadi.")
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
                print("[Telegram] Karne mesaji Telegram'a basariyla iletildi.")
                return True
            else:
                print(f"[Telegram] Telegram API hatasi: {data}")
                return False
    except Exception as e:
        print(f"[Telegram] Mesaj gonderilemedi: {e}")
        return False

def main():
    load_env()
    parser = argparse.ArgumentParser(description="Begonya Gölge İşlem Karnesi")
    parser.add_argument("--days", type=int, default=None, help="Özel gün penceresi (belirtilmezse ayın 1'inden bugüne)")
    parser.add_argument("--month", default=None, help="Ay filtresi YYYY-MM (varsayılan: bu ay TRT)")
    parser.add_argument("--all", action="store_true", help="Dönem olarak tüm zamanları seç")
    parser.add_argument("--telegram", action="store_true", help="Karneni Telegram'a mesaj olarak ilet")
    parser.add_argument("--json", action="store_true", help="JSON formatında çıktı")
    args = parser.parse_args()

    macro_path, outcome_path, active_path, user_shadow_path = find_evidence_files()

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

    target_month = args.month or datetime.datetime.now(TRT_TZ).strftime("%Y-%m")
    if args.all:
        stats = analyze_records(records, days=None, target_month=None)
    elif args.days is not None:
        stats = analyze_records(records, days=args.days, target_month=None)
    else:
        stats = analyze_records(records, days=None, target_month=target_month)
    all_stats = analyze_records(records, days=None, target_month=None)
    user_stats = analyze_user_shadow(user_shadow_path, target_month=target_month)

    if args.json:
        print(json.dumps({"monthly": stats, "all_time": all_stats, "user_shadow": user_stats}, indent=2, ensure_ascii=False))
    else:
        print(format_markdown_table(stats))

    if args.telegram:
        tg_text = format_telegram_message(stats, all_stats=all_stats, user_stats=user_stats)
        send_telegram_alert(tg_text)

if __name__ == "__main__":
    main()
