import json
import logging
import re
import urllib.request
import urllib.parse
from typing import Dict, Any, List, Optional
from pathlib import Path
import datetime
import sys
import time

ROOT_DIR = Path(__file__).parent.parent.resolve()
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import html
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

logger = logging.getLogger("TelegramNotifier")


def sanitize_unverified_price_levels(text: str) -> str:
    """Serbest biçimli LLM metinlerinden doğrulanmamış fiyat/seviye iddialarını temizler."""
    if not text:
        return ""

    patterns = [
        # Para birimi nitelikli fiyat/aralıklar: "$66,000", "$2,650-$2,680".
        r"(?:[$€£]\s*)\d[\d,]*(?:\.\d+)?(?:\s*[-–]\s*(?:[$€£]\s*)?\d[\d,]*(?:\.\d+)?)?",
        # Varlık nitelikli fiyat/aralıklar: "XAUUSD 2650-2680", "DXY 100.50".
        r"\b(?:XAUUSD|GOLD|BTCUSD|BTC|DXY|SPX|NAS100|EURUSD|USDJPY|GBPUSD|USDCAD|USDCHF)\s*(?:[:=]\s*)?(?:[$€£]\s*)?\d[\d,]*(?:\.\d+)?(?:\s*[-–]\s*(?:[$€£]\s*)?\d[\d,]*(?:\.\d+)?)?",
    ]

    cleaned = str(text)
    changed = False
    for pattern in patterns:
        cleaned, count = re.subn(pattern, "", cleaned, flags=re.IGNORECASE)
        changed = changed or count > 0

    if changed:
        cleaned = re.sub(r"\s{2,}", " ", cleaned)
        cleaned = re.sub(r"\(\s*\)", "", cleaned)
        cleaned += " [Doğrulanmış teknik fiyat seviyesi bu makro katmanda üretilmiyor.]"
    return cleaned.strip()


def _fmt(value: Any, spec: str = "") -> str:
    if value is None:
        return "VERİ YOK"
    try:
        return format(value, spec)
    except (TypeError, ValueError):
        return html.escape(str(value))


def _send_single_telegram_chunk(token: str, chat_id: str, text: str, parse_mode: str = "HTML", max_retries: int = 3) -> bool:
    """Tek bir mesaj parçasını iletir; 429 hız sınırı ve geçici hataları yönetir."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }

    current_parse_mode = parse_mode
    current_text = text

    for attempt in range(max_retries):
        payload["parse_mode"] = current_parse_mode
        payload["text"] = current_text
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=data,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=15) as response:
                res_json = json.loads(response.read().decode("utf-8"))
                if res_json.get("ok"):
                    logger.info("[TelegramNotifier] ✅ Telegram mesajı başarıyla iletildi.")
                    return True
                else:
                    logger.error(f"[TelegramNotifier] ❌ Telegram API hatası: {res_json}")
        except urllib.error.HTTPError as he:
            err_body = he.read().decode("utf-8", errors="ignore")
            logger.error(f"[TelegramNotifier] ❌ Telegram HTTPError {he.code}: {err_body}")
            if he.code == 429:
                try:
                    err_json = json.loads(err_body)
                    retry_after = int(err_json.get("parameters", {}).get("retry_after", 3))
                except Exception:
                    retry_after = 3
                logger.warning(f"[TelegramNotifier] ⚠️ Telegram 429 Hız Sınırı. {retry_after + 1}s bekleniyor (Deneme {attempt+1}/{max_retries})...")
                time.sleep(retry_after + 1)
                continue
            elif "can't parse entities" in err_body and current_parse_mode != "":
                logger.info("[TelegramNotifier] 🔄 Biçim hatası nedeniyle düz metin olarak deneniyor...")
                current_text = html.unescape(re.sub(r"<[^>]+>", "", current_text))
                current_parse_mode = ""
                time.sleep(0.5)
                continue
            elif "message is too long" in err_body:
                logger.warning("[TelegramNotifier] ⚠️ Mesaj uzunluğu hatası alındı, alt parçaya bölünüyor...")
                half = len(current_text) // 2
                split_idx = current_text.rfind("\n", 0, half)
                if split_idx == -1:
                    split_idx = half
                c1 = current_text[:split_idx]
                c2 = current_text[split_idx:]
                r1 = _send_single_telegram_chunk(token, chat_id, c1, parse_mode=current_parse_mode, max_retries=2)
                time.sleep(1.2)
                r2 = _send_single_telegram_chunk(token, chat_id, c2, parse_mode=current_parse_mode, max_retries=2)
                return r1 and r2
            return False
        except Exception as e:
            logger.error(f"[TelegramNotifier] ❌ Telegram mesajı gönderilirken istisna: {e}")
            if attempt < max_retries - 1:
                time.sleep(2)
                continue
            return False
    return False


def split_text_into_chunks(text: str, max_chunk_len: int = 3700) -> List[str]:
    """Metni mantıksal Telegram başlıklarına göre 3700 karakteri aşmayacak parçalara böler."""
    if len(text) <= max_chunk_len:
        return [text]

    chunks = []
    remaining = text

    split_markers = [
        "\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n💡 <b>EYLEM PLANI",
        "\n📝 <b>BAŞ STRATEJİST RAPORU:",
        "\n🔄 <b>KRİPTO SERMAYE AKIŞI",
        "\n🌐 <b>GÜNÜN ÇAPRAZ KUR",
        "\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n",
        "\n\n",
        "\n",
    ]

    while len(remaining) > max_chunk_len:
        cut_idx = -1
        for marker in split_markers:
            idx = remaining.rfind(marker, 0, max_chunk_len)
            if idx != -1 and idx > 800:
                cut_idx = idx
                break

        if cut_idx == -1:
            cut_idx = max_chunk_len

        chunk = remaining[:cut_idx].strip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[cut_idx:].strip()

    if remaining:
        chunks.append(remaining)

    total_parts = len(chunks)
    if total_parts > 1:
        formatted_chunks = []
        for i, chunk in enumerate(chunks, 1):
            if i == 1:
                chunk += f"\n\n<i>(Bölüm 1/{total_parts} | Devamı Aşağıda ⬇️)</i>"
            else:
                chunk = f"🌺 <b>BEGONYA | GÜNLÜK MAKRO BÜLTEN (Bölüm {i}/{total_parts})</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n" + chunk
            formatted_chunks.append(chunk)
        return formatted_chunks
    return chunks


def send_telegram_message(text: str, parse_mode: str = "HTML") -> bool:
    """Telegram Bot API üzerinden belirtilen CHAT_ID'ye mesaj gönderir."""
    token = TELEGRAM_BOT_TOKEN
    chat_id = TELEGRAM_CHAT_ID

    if not token or not chat_id:
        logger.warning("[TelegramNotifier] TELEGRAM_BOT_TOKEN veya TELEGRAM_CHAT_ID ayarlanmamış!")
        return False

    chunks = split_text_into_chunks(text, max_chunk_len=3700)
    all_ok = True
    for i, chunk in enumerate(chunks):
        if i > 0:
            time.sleep(1.5)
        sent = _send_single_telegram_chunk(token, chat_id, chunk, parse_mode=parse_mode)
        if not sent:
            all_ok = False
            logger.error(f"[TelegramNotifier] ❌ Mesaj parçası {i+1}/{len(chunks)} iletilemedi!")
    return all_ok


# ---------------------------------------------------------------------------
# %100 TÜRKÇE ÇEVİRİ VE YERELLEŞTİRME SÖZLÜKLERİ
# ---------------------------------------------------------------------------

REGIME_TR_MAP = {
    "Late-Cycle Overheating with Global Divergence": "Geç Döngü Aşırı Isınma ve Küresel Ayrışma (ABD Dirençli / Küresel Sanayi Yavaş)",
    "Late-Cycle Overheating with Global Divergence and T-0 Fast Stress Override": "Geç Döngü Aşırı Isınma, Küresel Ayrışma ve Anlık Piyasa Stresi",
    "Late-Cycle Overheating": "Geç Döngü Aşırı Isınma (Ekonomi Canlı / Enflasyon Baskısı)",
    "Reflationary Growth": "Reflasyonist Büyüme (Canlı Büyüme ve Dengeli Enflasyon)",
    "Reflation": "Reflasyonist Büyüme",
    "Goldilocks": "İdeal Denge (Ilımlı Büyüme ve Düşük Enflasyon)",
    "Deflationary Slowdown": "Deflasyonist Yavaşlama (Durgunluk ve Fiyat Gerilemesi)",
    "Deflation": "Deflasyonist Daralma",
    "Stagflationary Overheating": "Stagflasyon (Düşük Büyüme ve Yüksek Enflasyon)",
    "Stagflation": "Stagflasyon (Düşük Büyüme ve Yüksek Enflasyon)",
    "STAGFLATION_RISK": "Stagflasyon Riski",
    "UNAVAILABLE": "Veri Yok",
}

YIELD_CURVE_TR_MAP = {
    "Bear Steepening": "Ayı Dikleşmesi (Uzun Vadeli Faizler Yükseliyor / Tahvil Satışı)",
    "Bull Steepening": "Boğa Dikleşmesi (Kısa Vadeli Faizler Düşüyor / İndirim Beklentisi)",
    "Bear Flattening": "Ayı Yatıklaşması (Kısa Vadeli Faizler Yükseliyor / Sıkılaşma)",
    "Bull Flattening": "Boğa Yatıklaşması (Uzun Vadeli Faizler Düşüyor / Yavaşlama)",
    "Range-bound Slope": "Yatay Getiri Eğrisi (Gürültü Bandı / Dengeli Eğim)",
    "Inverted": "Ters Getiri Eğrisi (Resesyon Uyarısı)",
    "Normal": "Normal Getiri Eğrisi (Sağlıklı Seyir)",
}

SIGNAL_TR_MAP = {
    "STABLE": "Dengeli / Yatay",
    "RISING": "Yükseliyor",
    "FALLING": "Geriliyor",
    "MIXED": "Karışık / Ayrışmalı",
    "EXPANDING": "Genişliyor",
    "CONTRACTING": "Daralıyor",
    "COOLING": "Soğuyor / Dengeleniyor",
    "RESILIENT": "Dirençli / Güçlü",
    "WEAKENING": "Zayıflıyor",
    "BROAD_EXPANSION": "Genele Yayılan Genişleme",
    "BROAD_CONTRACTION": "Genele Yayılan Daralma",
    "UNAVAILABLE": "Veri Yok",
}

POLICY_PATH_TR_MAP = {
    "MARKET_PRICES_HIGHER_POLICY_PATH": "Daha Yüksek / Şahin Faiz Patikası Fiyatlanıyor",
    "MARKET_PRICES_LOWER_POLICY_PATH": "Faiz İndirimi / Güvercin Patika Fiyatlanıyor",
    "NEAR_POLICY": "Mevcut Politika Faiziyle Uyumlu (Nötr)",
    "UNAVAILABLE": "Veri Yok",
}

CONSISTENCY_TR_MAP = {
    "ALIGNED": "Uyumlu",
    "DIVERGENT": "Sapma Var",
    "UNAVAILABLE": "Veri Yok",
}

GATE_SOURCE_TR_MAP = {
    "deterministic_metrics_only": "Deterministik Makro Metrik Motoru",
    "UNAVAILABLE": "Veri Yok",
}

DOMINANCE_TR_MAP = {
    "ALT_CAPITAL_DISPERSION": "Altcoinlere Sermaye Dağılımı",
    "BTC_CONCENTRATION": "Bitcoin Hakimiyeti / Sermaye Toplanması",
    "ALT_RISK_OFF_BLEED": "Altcoinlerden Riskten Kaçış Çıkışı",
    "ALT_DECOUPLED_RESILIENCE": "Altcoinlerde Bağımsız Direnç",
    "NEUTRAL_DOMINANCE": "Dengeli / Nötr Hakimiyet",
}

SECTOR_TR_MAP = {
    "HIGH_BETA_L1_L2": "Yüksek Beta Katman-1 / Katman-2",
    "LEGACY_PAYMENT_INFRA": "Köklü Ödeme ve Altyapı",
    "AI_SECTOR": "Yapay Zeka Sektörü",
    "DEFI_GAMING_MIDCAP": "Merkeziyetsiz Finans (DeFi) ve Oyun",
    "MEME_SECTOR": "Meme Coin Sektörü",
    "BELİRSİZ": "Belirsiz",
}

COUNTRY_TR_MAP = {
    "USD": "ABD",
    "EUR": "Euro Bölgesi",
    "GBP": "İngiltere",
    "JPY": "Japonya",
    "CAD": "Kanada",
    "AUD": "Avustralya",
    "NZD": "Yeni Zelanda",
    "CHF": "İsviçre",
    "CNY": "Çin",
    "ALL": "Küresel",
}

CALENDAR_TITLE_EXACT_TR = {
    "Non-Farm Employment Change": "Tarım Dışı İstihdam Değişimi (NFP)",
    "Unemployment Rate": "İşsizlik Oranı",
    "Average Hourly Earnings m/m": "Ortalama Saatlik Kazançlar (Aylık)",
    "Unemployment Claims": "Haftalık İşsizlik Başvuruları",
    "ADP Non-Farm Employment Change": "ADP Özel Sektör İstihdam Değişimi",
    "JOLTS Job Openings": "JOLTS Açık İş Pozisyonları",
    "Employment Change": "İstihdam Değişimi",
    "CPI m/m": "Aylık Tüketici Fiyat Endeksi (TÜFE)",
    "CPI y/y": "Yıllık Tüketici Fiyat Endeksi (TÜFE)",
    "Core CPI m/m": "Aylık Çekirdek TÜFE",
    "Core CPI y/y": "Yıllık Çekirdek TÜFE",
    "Core PCE Price Index m/m": "Aylık Çekirdek PCE Fiyat Endeksi",
    "PPI m/m": "Aylık Üretici Fiyat Endeksi (ÜFE)",
    "Core PPI m/m": "Aylık Çekirdek ÜFE",
    "Prelim GDP q/q": "Öncü Çeyreklik GSYİH Büyümesi",
    "Advance GDP q/q": "İlk Öncü Çeyreklik GSYİH Büyümesi",
    "Final GDP q/q": "Nihai Çeyreklik GSYİH Büyümesi",
    "GDP m/m": "Aylık GSYİH Değişimi",
    "GDP q/q": "Çeyreklik GSYİH Büyümesi",
    "Retail Sales m/m": "Aylık Perakende Satışlar",
    "Core Retail Sales m/m": "Aylık Çekirdek Perakende Satışlar",
    "Federal Funds Rate": "Fed Politika Faizi Kararı",
    "FOMC Statement": "Fed (FOMC) Para Politikası Metni",
    "FOMC Press Conference": "Fed (FOMC) Basın Toplantısı",
    "FOMC Economic Projections": "Fed (FOMC) Ekonomik Projeksiyonlar",
    "FOMC Meeting Minutes": "Fed (FOMC) Toplantı Tutanakları",
    "Fed Chair Powell Speaks": "Fed Başkanı Powell Konuşması",
    "Fed Chair Powell Testifies": "Fed Başkanı Powell Sunumu",
    "Main Refinancing Rate": "Avrupa Merkez Bankası Faiz Kararı",
    "Monetary Policy Statement": "Para Politikası Açıklaması",
    "ECB Press Conference": "Avrupa Merkez Bankası Basın Toplantısı",
    "ECB President Lagarde Speaks": "Avrupa Merkez Bankası Başkanı Lagarde Konuşması",
    "Official Bank Rate": "İngiltere Merkez Bankası Faiz Kararı",
    "MPC Official Bank Rate Votes": "İngiltere Para Politikası Kurulu Faiz Oylaması",
    "BOE Gov Bailey Speaks": "İngiltere Merkez Bankası Başkanı Bailey Konuşması",
    "Overnight Rate": "Kanada Merkez Bankası Gecelik Faiz Kararı",
    "BOC Rate Statement": "Kanada Merkez Bankası Faiz Açıklaması",
    "BOC Press Conference": "Kanada Merkez Bankası Basın Toplantısı",
    "BOJ Policy Rate": "Japonya Merkez Bankası Faiz Kararı",
    "BOJ Press Conference": "Japonya Merkez Bankası Basın Toplantısı",
    "Cash Rate": "Avustralya Merkez Bankası Faiz Kararı",
    "RBA Rate Statement": "Avustralya Merkez Bankası Faiz Metni",
    "Official Cash Rate": "Yeni Zelanda Merkez Bankası Faiz Kararı",
    "RBNZ Rate Statement": "Yeni Zelanda Merkez Bankası Faiz Metni",
    "SNB Policy Rate": "İsviçre Merkez Bankası Faiz Kararı",
    "ISM Manufacturing PMI": "ISM İmalat Satın Alma Yöneticileri Endeksi (PMI)",
    "ISM Services PMI": "ISM Hizmetler PMI",
    "Flash Manufacturing PMI": "Öncü İmalat PMI",
    "Flash Services PMI": "Öncü Hizmetler PMI",
    "Empire State Manufacturing Index": "Empire State İmalat Endeksi",
    "Philly Fed Manufacturing Index": "Philadelphia Fed İmalat Endeksi",
    "Prelim UoM Consumer Sentiment": "Michigan Öncü Tüketici Güven Endeksi",
    "CB Consumer Confidence": "Tüketici Güven Endeksi",
    "Existing Home Sales": "Mevcut Konut Satışları",
    "Pending Home Sales m/m": "Bekleyen Konut Satışları (Aylık)",
    "Durable Goods Orders m/m": "Dayanıklı Mal Siparişleri (Aylık)",
    "Core Durable Goods Orders m/m": "Çekirdek Dayanıklı Mal Siparişleri (Aylık)",
    "Tokyo Core CPI y/y": "Tokyo Yıllık Çekirdek TÜFE",
    "German Prelim CPI m/m": "Almanya Aylık Öncü TÜFE",
    "Trimmed Mean CPI m/m": "Aylık Budanmış Ortalama TÜFE",
    "Trimmed Mean CPI q/q": "Çeyreklik Budanmış Ortalama TÜFE",
    "Trimmed Mean CPI y/y": "Yıllık Budanmış Ortalama TÜFE",
}


def translate_regime_tr(raw_regime: Any) -> str:
    text = str(raw_regime or "").strip()
    if not text:
        return "Geç Döngü Aşırı Isınma"
    if text in REGIME_TR_MAP:
        return REGIME_TR_MAP[text]
    replacements = [
        ("Late-Cycle Overheating", "Geç Döngü Aşırı Isınma"),
        ("with Global Divergence", "ve Küresel Ayrışma"),
        ("and T-0 Fast Stress Override", "ve Anlık Piyasa Stresi Devre Kesicisi"),
        ("with High Real Rates", "ve Yüksek Reel Faizler"),
        ("Reflationary Growth", "Reflasyonist Büyüme"),
        ("Deflationary Slowdown", "Deflasyonist Yavaşlama"),
        ("Stagflationary Overheating", "Stagflasyonist Aşırı Isınma"),
        ("Stagflation", "Stagflasyon"),
        ("Goldilocks", "İdeal Denge (Goldilocks)"),
    ]
    out = text
    for src, dst in replacements:
        out = re.sub(re.escape(src), dst, out, flags=re.IGNORECASE)
    return out


def clean_metric_label_tr(raw: Any) -> str:
    """Metrik açıklamalarındaki hibrit İngilizce kelimeleri temiz Türkçeye dönüştürür."""
    if raw is None:
        return "VERİ YOK"
    t = str(raw).strip()
    replacements = [
        ("High Fırsat Maliyeti", "Yüksek Fırsat Maliyeti"),
        ("Low (", "Düşük Baskı ("),
        ("Moderate (", "Ilımlı / Dengeli ("),
        (" (Benign)", ""),
        (" (Distress)", ""),
        (" (Accommodative)", ""),
        (" (Restrictive)", ""),
        ("'NEUTRAL_RANGE'", "'Yatay Bant'"),
        ("NEUTRAL_RANGE", "Yatay Bant"),
        ("LONG_ONLY", "Sadece Alım"),
        ("SHORT_ONLY", "Sadece Satış"),
        ("DEFENSIVE_HOLD", "Savunma / Bekle"),
        ("Yeni Long Kısıtlanır", "Yeni Alım Kısıtlanır"),
    ]
    for src, dst in replacements:
        t = t.replace(src, dst)
    return t


def translate_source_tr(raw_source: Any) -> str:
    s = str(raw_source or "").strip()
    if not s:
        return "VERİ KAYNAĞI YOK"
    if "Bank of England official Bank Rate" in s:
        return "İngiltere Merkez Bankası Resmi Politika Faizi"
    if "Bank of England official 2Y" in s:
        return "İngiltere Merkez Bankası 2Y Tahvil"
    if "Bank of Canada official Target" in s:
        return "Kanada Merkez Bankası Resmi Gecelik Faiz Hedefi"
    if "Bank of Canada Valet API" in s:
        return "Kanada Merkez Bankası Resmi Veri Akışı"
    if s.startswith("MT5"):
        return s.replace("MT5 Broker Feed", "MT5 Doğrudan Akış").replace("MT5 Direct", "MT5 Doğrudan Akış")
    if s.startswith("yfinance"):
        return s.replace("yfinance", "Yahoo Finans")
    if s.startswith("FRED API"):
        return s.replace("FRED API", "ABD Merkez Bankası (FRED)")
    return s


def translate_gate_short_tr(gate: Any) -> str:
    g = str(gate or "").upper()
    if "LONG" in g:
        return "Sadece Alım"
    if "SHORT" in g:
        return "Sadece Satış"
    if "RANGE" in g:
        return "Yatay Bant"
    if "DEFENSIVE" in g or "HOLD" in g or "NO_TRADE" in g:
        return "Savunma / İşlem Kapalı"
    return "Nötr"


def translate_calendar_title_tr(raw_title: Any) -> str:
    title = str(raw_title or "").strip()
    if not title:
        return "Ekonomik Veri Açıklaması"
    if title in CALENDAR_TITLE_EXACT_TR:
        return CALENDAR_TITLE_EXACT_TR[title]

    out = title
    word_map = [
        ("Prelim", "Öncü"),
        ("Final", "Nihai"),
        ("Flash", "Öncü"),
        ("Advance", "İlk Öncü"),
        ("Core", "Çekirdek"),
        ("Unemployment Claims", "Haftalık İşsizlik Başvuruları"),
        ("Unemployment Rate", "İşsizlik Oranı"),
        ("Employment Change", "İstihdam Değişimi"),
        ("Retail Sales", "Perakende Satışlar"),
        ("Consumer Confidence", "Tüketici Güveni"),
        ("Consumer Sentiment", "Tüketici Güveni"),
        ("Manufacturing PMI", "İmalat PMI"),
        ("Services PMI", "Hizmetler PMI"),
        ("Interest Rate Decision", "Faiz Kararı"),
        ("Rate Decision", "Faiz Kararı"),
        ("Rate Statement", "Faiz Metni"),
        ("Press Conference", "Basın Toplantısı"),
        ("Monetary Policy", "Para Politikası"),
        ("Meeting Minutes", "Toplantı Tutanakları"),
        ("Trade Balance", "Dış Ticaret Dengesi"),
        ("Industrial Production", "Sanayi Üretimi"),
        ("Building Permits", "İnşaat İzinleri"),
        ("Housing Starts", "Konut Başlangıçları"),
        ("Speaks", "Konuşması"),
        ("Testifies", "Sunumu"),
        ("m/m", "(Aylık)"),
        ("y/y", "(Yıllık)"),
        ("q/q", "(Çeyreklik)"),
    ]
    for src, dst in word_map:
        out = re.sub(rf"\b{re.escape(src)}\b", dst, out, flags=re.IGNORECASE)
    return out


def build_three_horizon_strategy(
    strat: Dict[str, Any],
    gates: Dict[str, str],
    risk_score: float,
    capital_pres: bool,
    tot: Dict[str, Any],
    risk_multiplier: float = 1.0,
    metrics: Optional[Dict[str, Any]] = None,
) -> str:
    """Doğrulanmamış fiyat seviyesi üretmeden kanıt odaklı 3 zaman ufuklu Türkçe eylem planı oluşturur."""

    metrics = metrics or {}
    real_yield = metrics.get("real_yield_info", {}).get("real_yield_pct")
    transatlantic = metrics.get("transatlantic_analysis", {})
    spread_bps = transatlantic.get("spread_bps")
    t0 = metrics.get("t0_fast_stress_analysis", {})
    stress = bool(t0.get("fast_stress_override"))
    brent = metrics.get("brent_level")
    energy_penalty = bool(tot.get("eurusd_energy_penalty"))

    today_items = []

    xau = (gates.get("XAUUSD") or "").upper()
    if "LONG" in xau:
        today_items.append(
            "• 🟡 <b>Altın (XAUUSD):</b> Makro izin <b>Sadece Alım</b>; reel faiz ve dolar tarafındaki görünümle uyumlu SMC alım kurulumlarını izle."
        )
    elif "SHORT" in xau:
        today_items.append(
            "• 🟡 <b>Altın (XAUUSD):</b> Savunmacı <b>Sadece Satış</b> kapısı açık; yalnızca teyitli SMC kurulumlarıyla ilerle."
        )
    elif "RANGE" in xau:
        reason = (
            f"reel getiri %{float(real_yield):.2f}"
            if isinstance(real_yield, (int, float))
            else "reel getiri ve veri doğrulaması"
        )
        today_items.append(
            f"• 🟡 <b>Altın (XAUUSD):</b> <b>Yatay Bant (Yönsüz)</b>; makro kanıt {reason} nedeniyle net yön teyidi oluşmadan beklemede."
        )
    else:
        today_items.append(
            "• 🟡 <b>Altın (XAUUSD):</b> Yeni yönlü pozisyon kapalı; teknik ve makro teyit bekle."
        )

    btc = (gates.get("BTC") or gates.get("BTCUSD") or "").upper()
    if "SHORT" in btc:
        today_items.append(
            "• 🔵 <b>Bitcoin (BTCUSD):</b> <b>Sadece Satış</b> makro kapısı açık; yüksek oynaklık nedeniyle seçici SMC teyidi bekle."
        )
    elif "LONG" in btc:
        today_items.append(
            f"• 🔵 <b>Bitcoin (BTCUSD):</b> <b>Sadece Alım</b> makro kapısı açık; {risk_multiplier}x risk çarpanıyla yalnızca teyitli kurulumları izle."
        )
    elif "DEFENSIVE" in btc or "HOLD" in btc:
        today_items.append(
            "• 🔵 <b>Bitcoin (BTCUSD):</b> <b>Savunma / Beklemede</b>; yeni yönlü pozisyon açma."
        )
    else:
        today_items.append(
            "• 🔵 <b>Bitcoin (BTCUSD):</b> <b>Yatay Bant (Yönsüz)</b>; makro üstünlük oluşmadan yön kovalama."
        )

    crypto_rot = (
        metrics.get("crypto_rotation")
        if isinstance(metrics.get("crypto_rotation"), dict) and metrics.get("crypto_rotation")
        else metrics.get("crypto_rotation_analysis", {})
        if isinstance(metrics.get("crypto_rotation_analysis"), dict)
        else {}
    )
    rot_dir = str(crypto_rot.get("target_macro_direction", "")).upper()
    smc_targets = crypto_rot.get("on_demand_smc_targets", [])
    vetoed_map = crypto_rot.get("vetoed_symbols", {})
    if "SHORT" in btc or rot_dir == "SHORT":
        if smc_targets:
            t_list = ", ".join(
                f"{html.escape(str(t.get('smc_symbol') or t.get('coin')))} ({t.get('rotation_score', 0)}/100)"
                for t in smc_targets
                if isinstance(t, dict)
            )
            veto_note = (
                f" | Açığa Satış Sıkıştırması Vetosu: {', '.join(list(vetoed_map.keys())[:3])}"
                if isinstance(vetoed_map, dict) and vetoed_map
                else ""
            )
            today_items.append(
                f"• 🔄 <b>Altcoin Rotasyonu (Sadece Satış):</b> BTC'ye karşı göreli zayıf ve sermaye çıkışı onaylı "
                f"<b>{t_list}</b> hedeflerinde seçici SMC satış kurulumu ara{veto_note}."
            )
        else:
            today_items.append(
                "• 🔄 <b>Altcoin Rotasyonu (Sadece Satış):</b> Makro yön satış; ancak ≥65 puan eşiğini geçen altcoin yok, beklemede kal."
            )
    elif "LONG" in btc or rot_dir == "LONG":
        if smc_targets:
            t_list = ", ".join(
                f"{html.escape(str(t.get('smc_symbol') or t.get('coin')))} ({t.get('rotation_score', 0)}/100)"
                for t in smc_targets
                if isinstance(t, dict)
            )
            today_items.append(
                f"• 🔄 <b>Altcoin Rotasyonu (Sadece Alım):</b> BTC ve ETH'ye karşı göreli güçlü (bağıl hacim ve açık pozisyon onaylı) "
                f"<b>{t_list}</b> hedeflerinde seçici SMC alım kurulumu ara."
            )
        else:
            today_items.append(
                "• 🔄 <b>Altcoin Rotasyonu (Sadece Alım):</b> Makro yön alım; ancak ≥65 puan rotasyon eşiğini geçen altcoin henüz yok."
            )
    elif "DEFENSIVE" in btc or "HOLD" in btc or rot_dir == "DEFENSIVE_HOLD":
        today_items.append(
            "• 🔄 <b>Altcoin Rotasyonu:</b> Savunma modu aktif; altcoinlerde yönlü SMC taraması kapalı."
        )
    else:
        today_items.append(
            "• 🔄 <b>Altcoin Rotasyonu:</b> Makro BTC kapısı yönsüz yatay bantta; altcoinlerde yeni yönlü rotasyon işlemi açma."
        )

    eur = (gates.get("EURUSD") or "").upper()
    if "SHORT" in eur:
        today_items.append(
            "• 💶 <b>EURUSD:</b> Faiz farkı, enerji maliyeti ve dolar teyidi düşüş yönlü; yalnızca <b>Satış</b> kurulumlarını takip et."
        )
    elif "LONG" in eur:
        today_items.append(
            "• 💶 <b>EURUSD:</b> Dolar zayıflığı ve transatlantik getiri desteğiyle <b>Alım</b> yönü açık; teknik teyit bekle."
        )
    else:
        context = (
            f"ABD-Almanya tahvil makası {float(spread_bps):+.1f} bps"
            if isinstance(spread_bps, (int, float))
            else "transatlantik tahvil makası"
        )
        today_items.append(
            f"• 💶 <b>EURUSD:</b> <b>Yatay Bant (Yönsüz)</b>; {context} görünümünde net yön için ek teyit gerekiyor."
        )

    spx = (gates.get("SPX") or gates.get("SPX_NAS100") or "").upper()
    if "SHORT" in spx:
        today_items.append(
            "• 🇺🇸 <b>Endeksler (SPX / NAS100):</b> <b>Sadece Satış</b> yalnızca likidite daralması ve düşük oynaklık rehaveti koşuluyla geçerli."
        )
    elif "LONG" in spx:
        today_items.append(
            f"• 🇺🇸 <b>Endeksler (SPX / NAS100):</b> <b>Sadece Alım</b> makro kapısı açık; {risk_multiplier}x risk çarpanıyla yalnızca teyitli kurulumları izle."
        )
    elif "DEFENSIVE" in spx or "HOLD" in spx:
        today_items.append(
            "• 🇺🇸 <b>Endeksler (SPX / NAS100):</b> Savunma modu aktif; yeni yönlü risk alma."
        )
    else:
        today_items.append(
            "• 🇺🇸 <b>Endeksler (SPX / NAS100):</b> <b>Yatay Bant (Yönsüz)</b>; faiz ve likidite teyidi olmadan yön kovalama."
        )

    pair_labels = [
        ("USDJPY", "Dolar / Japon Yeni"),
        ("GBPUSD", "İngiliz Sterlini / Dolar"),
        ("USDCAD", "Dolar / Kanada Doları"),
        ("USDCHF", "Dolar / İsviçre Frangı"),
        ("AUDUSD", "Avustralya Doları / Dolar"),
        ("NZDUSD", "Yeni Zelanda Doları / Dolar"),
    ]
    for symbol, label in pair_labels:
        gate = (gates.get(symbol) or "").upper()
        if "LONG" in gate:
            text = "<b>Sadece Alım</b> makro kapısı açık; teknik SMC kurulumu bekle."
        elif "SHORT" in gate:
            text = "<b>Sadece Satış</b> makro kapısı açık; teknik SMC kurulumu bekle."
        elif "DEFENSIVE" in gate or "HOLD" in gate:
            text = "Savunma modunda; yeni yönlü pozisyon açma."
        else:
            text = "<b>Yatay Bant (Yönsüz)</b>; net yön teyidi bekle."
        today_items.append(f"• {label} ({symbol}): {text}")

    stress_line = (
        "Anlık piyasa stresi (T-0) devrede; bugün yeni yönsel riski sınırlandır."
        if stress
        else "Anlık piyasa stresi (T-0) sakin; yönsel işlemler için bağımsız SMC teyidi bekle."
    )
    today_items.append(f"• <b>Risk Yönetimi:</b> {stress_line}")

    strat_week = sanitize_unverified_price_levels(str(strat.get("horizon_this_week") or "").strip())
    strat_month = sanitize_unverified_price_levels(str(strat.get("horizon_this_month") or "").strip())

    week = strat_week or (
        "Bu hafta odak: transatlantik faiz farkı, reel getiri, dolar momentumu ve Fed net likidite yönünün aynı sinyali üretip üretmediğini izlemek."
    )
    if isinstance(brent, (int, float)) and energy_penalty and "enerji" not in week.lower():
        week += " Euro Bölgesi üzerindeki enerji ve dış ticaret hadleri baskısı EURUSD tarafında ayrıca izlenecek."

    month = strat_month or (
        "Bu ay odak: büyüme, enflasyon ve istihdam verileri ile merkez bankası politika beklentilerinin ayrışıp ayrışmadığını izlemek; tek faktörle rejim değişimi yapmamak."
    )

    return (
        "<b>1. BUGÜN:</b>\n"
        + "\n".join(today_items)
        + "\n\n<b>2. BU HAFTA:</b>\n• "
        + html.escape(week, quote=False)
        + "\n\n<b>3. BU AY:</b>\n• "
        + html.escape(month, quote=False)
    )


def format_morning_briefing(pipeline_result: Dict[str, Any], upcoming_events: Optional[List[Dict[str, Any]]] = None) -> str:
    """Makro boru hattı çıktısından %100 Türkçe, zengin verili ve 3 ufuklu Sabah Makro Bülteni üretir."""
    strat = pipeline_result.get("final_output") or {}
    metrics = pipeline_result.get("processed_metrics") or {}

    # 1. Tarih & Zaman
    now_str = datetime.datetime.now().strftime("%d.%m.%Y - %H:%M")

    # 2. Rejim ve Risk
    raw_regime = strat.get("primary_regime") or metrics.get("cycle_diagnosis", {}).get("regime_diagnosis") or "Geç Döngü Aşırı Isınma"
    regime = html.escape(translate_regime_tr(raw_regime), quote=False)

    capital_pres = bool(strat.get("capital_preservation_mode", False))

    credit_level = str(metrics.get("credit_spread_analysis", {}).get("stress_level", ""))
    nfci_value = metrics.get("financial_conditions_analysis", {}).get("nfci_value")
    vix_level = metrics.get("t0_fast_stress_analysis", {}).get("vix_level")
    fast_stress_active = bool(metrics.get("t0_fast_stress_analysis", {}).get("fast_stress_override"))
    deterministic_high_risk = (
        fast_stress_active
        or (isinstance(vix_level, (int, float)) and float(vix_level) >= 25.0)
        or "Distress" in credit_level
        or "Şiddetli" in credit_level
    )
    deterministic_elevated_risk = (
        not deterministic_high_risk
        and (
            (isinstance(vix_level, (int, float)) and float(vix_level) >= 20.0)
            or "Orta Düzey" in credit_level
            or (isinstance(nfci_value, (int, float)) and float(nfci_value) >= 0.5)
        )
    )
    risk_state = (
        "YÜKSEK / SAVUNMA"
        if deterministic_high_risk
        else "ORTA / TEMKİNLİ"
        if deterministic_elevated_risk
        else "DÜŞÜK / OLAĞAN"
    )
    deterministic_risk_multiplier = 0.25 if deterministic_high_risk else 0.50 if deterministic_elevated_risk else 0.85
    risk_score = 1.0 if deterministic_high_risk else 0.60 if deterministic_elevated_risk else 0.20
    risk_multiplier = deterministic_risk_multiplier

    # 3. Zengin Metrikler
    yc = metrics.get("yield_curve", {})
    raw_yc_regime = yc.get("regime", "Bear Steepening")
    yc_regime_tr = YIELD_CURVE_TR_MAP.get(raw_yc_regime, translate_regime_tr(raw_yc_regime))

    t0_stress = metrics.get("t0_fast_stress_analysis", {})
    transatlantic = metrics.get("transatlantic_analysis", {})
    liq_dyn = metrics.get("liquidity_dynamics", {})
    nfci = metrics.get("financial_conditions_analysis", {})
    dxy_t = metrics.get("dxy_trend_analysis", {})
    ry = metrics.get("real_yield_info", {})
    tot = metrics.get("terms_of_trade_energy_analysis", {})
    cg = metrics.get("copper_gold_analysis", {})
    credit = metrics.get("credit_spread_analysis", {})
    cycle = metrics.get("cycle_diagnosis", {})
    claims = metrics.get("jobless_claims_analysis", {})
    economic_panel = metrics.get("economic_regime_snapshot", {})
    policy_panel = metrics.get("policy_expectations", {})
    uk_policy = economic_panel.get("uk_policy", {})
    canada_policy = economic_panel.get("canada_policy", {})
    euro_macro = economic_panel.get("euro_area_macro", {})
    japan_policy = economic_panel.get("japan_policy", {})
    swiss_policy = economic_panel.get("swiss_policy", {})
    infl_exp_panel = economic_panel.get("inflation_expectations_regime", {})
    bond_vol = metrics.get("bond_volatility_analysis", {})
    surprise_mom = metrics.get("surprise_momentum", {})
    cftc_cot = metrics.get("cftc_cot_analysis", {})
    ff_curve = policy_panel.get("fed_funds_futures_curve", {})

    # Yetkili icra katmanı: Yalnızca deterministik metrik kapıları gösterilir (LLM tavsiyesi gösterilmez).
    deterministic = pipeline_result.get("deterministic_execution_gates") or {}
    gates = deterministic.get("execution_bias_gates") or {}
    raw_gate_source = str(deterministic.get("source", "UNAVAILABLE"))
    gate_source_tr = GATE_SOURCE_TR_MAP.get(raw_gate_source, raw_gate_source)
    gate_evidence = deterministic.get("evidence") or {}
    gate_reasons = deterministic.get("gate_reasons") or {}

    def evidence_line(symbol: str, label: str) -> str:
        item = gate_evidence.get(symbol, {})
        bullish = item.get("bullish_factors", [])
        bearish = item.get("bearish_factors", [])
        if bullish or bearish:
            return (
                f"  └ {label}: +{len(bullish)} destekleyici faktör | "
                f"-{len(bearish)} karşıt faktör"
            )
        basis = item.get("gate_basis") or gate_reasons.get(symbol)
        if not basis or basis == "deterministic base bias":
            basis_tr = "Deterministik temel makro denge"
        else:
            basis_tr = str(basis)
        return f"  └ {label}: {html.escape(basis_tr)}"

    # Risk Durumu İkonu
    risk_icon = (
        "🛑 " + risk_state
        if risk_state.startswith("YÜKSEK")
        else "⚠️ " + risk_state
        if risk_state.startswith("ORTA")
        else "🟢 " + risk_state
    )

    stress_status = "⚠️ DEVREDE (Oynaklık Yüksek)" if t0_stress.get("fast_stress_override") else "✅ Sakin (Olağan Seyir)"

    # Kapı İkonları & %100 Türkçe Açıklamalar
    def gate_badge(g: str) -> str:
        g_up = (g or "").upper()
        if "LONG" in g_up:
            return "🟢 <b>SADECE ALIM</b>"
        elif "SHORT" in g_up:
            return "🔴 <b>SADECE SATIŞ</b>"
        elif "RANGE" in g_up:
            return "🟡 <b>YATAY BANT (Yönsüz)</b>"
        elif "DEFENSIVE" in g_up or "HOLD" in g_up or "NO_TRADE" in g_up:
            return "🛑 <b>BEKLE / İŞLEM AÇMA (Savunma Modu)</b>"
        return "⚪ <b>NÖTR / ÇİFT YÖNLÜ</b>"

    xau_gate = gate_badge(gates.get("XAUUSD", "NO_TRADE"))
    btc_gate = gate_badge(gates.get("BTC") or gates.get("BTCUSD") or "NO_TRADE")
    eur_gate = gate_badge(gates.get("EURUSD", "NO_TRADE"))
    spx_gate = gate_badge(gates.get("SPX") or gates.get("SPX_NAS100") or "NO_TRADE")

    # Çapraz Kur & Kripto Göreli Değer Radarı
    regime_st = metrics.get("regime_state", {})
    cross_analysis = metrics.get("cross_pairs_analysis", {})
    cross_gates = cross_analysis.get("cross_gates", {}) or regime_st.get("cross_pair_gates", {}) or {}
    yield_spreads = cross_analysis.get("yield_spreads_bps", {})
    comm_rocs = cross_analysis.get("commodity_rocs", {})
    sol_info = cross_analysis.get("sol_btc_analysis", {})

    # Dolar Majörleri Kapıları
    usdjpy_gate = gate_badge(cross_gates.get("USDJPY", gates.get("USDJPY", "NO_TRADE")))
    gbpusd_gate = gate_badge(cross_gates.get("GBPUSD", gates.get("GBPUSD", "NO_TRADE")))
    usdcad_gate = gate_badge(cross_gates.get("USDCAD", gates.get("USDCAD", "NO_TRADE")))
    usdchf_gate = gate_badge(cross_gates.get("USDCHF", gates.get("USDCHF", "NO_TRADE")))
    audusd_gate = gate_badge(cross_gates.get("AUDUSD", gates.get("AUDUSD", "NO_TRADE")))
    nzdusd_gate = gate_badge(cross_gates.get("NZDUSD", gates.get("NZDUSD", "NO_TRADE")))

    # Çapraz Kur & Kripto Göreli Değer Radarı
    audcad_gate = gate_badge(cross_gates.get("AUDCAD", gates.get("AUDCAD", "NO_TRADE")))
    cadjpy_gate = gate_badge(cross_gates.get("CADJPY", gates.get("CADJPY", "NO_TRADE")))
    nzdcad_gate = gate_badge(cross_gates.get("NZDCAD", gates.get("NZDCAD", "NO_TRADE")))
    eurgbp_gate = gate_badge(cross_gates.get("EURGBP", gates.get("EURGBP", "NO_TRADE")))
    gbpjpy_gate = gate_badge(cross_gates.get("GBPJPY", gates.get("GBPJPY", "NO_TRADE")))
    sol_gate = gate_badge(cross_gates.get("SOL", gates.get("SOL", "NO_TRADE")))

    au_ca_spread = yield_spreads.get("AU_CA_2Y", regime_st.get("spread_au_ca_2y_bps", 0.0))
    brent_roc = comm_rocs.get("brent_roc_20d", regime_st.get("brent_roc_20d", 0.0))
    ca_spread_delta = yield_spreads.get("delta_CA_US_5d", regime_st.get("spread_ca_us_2y_delta_5d", 0.0))
    gb_spread_delta = yield_spreads.get("delta_GB_US_5d", regime_st.get("spread_gb_us_2y_delta_5d", 0.0))
    dairy_roc = comm_rocs.get("dairy_gdt_roc_20d", regime_st.get("dairy_gdt_roc_20d", 0.0))
    au_nz_delta = regime_st.get("spread_au_nz_2y_delta_5d", 0.0)
    sol_btc_roc = sol_info.get("sol_btc_roc_5d", regime_st.get("sol_btc_roc_5d", 0.0))
    sol_4h_broken = regime_st.get("sol_btc_4h_structure_broken", False)
    cross_data_quality = cross_analysis.get("data_quality", {})

    market_price_context = metrics.get("market_price_context", {})
    source_consistency = metrics.get("market_source_consistency", {})
    treasury_consistency = source_consistency.get("treasury_curve", {})

    def price_snapshot(symbol: str, label: str, decimals: int = 2) -> str:
        data = market_price_context.get(symbol, {})
        value = data.get("value")
        source = translate_source_tr(data.get("source"))
        if value is None:
            return f"  └ {label}: VERİ YOK"
        try:
            price_text = f"{float(value):,.{decimals}f}"
        except (TypeError, ValueError):
            price_text = html.escape(str(value))
        return f"  └ {label}: {price_text} | Kaynak: {html.escape(source)}"

    # NZDCAD radar notu
    if cross_data_quality.get("status") == "UNAVAILABLE":
        nzdcad_subtext = "Göreli değer verisi eksik; yönlü NZDCAD kapısı devre dışı."
    elif isinstance(dairy_roc, (int, float)) and isinstance(au_nz_delta, (int, float)) and abs(dairy_roc) <= 0.01 and au_nz_delta != 0.0:
        nzdcad_subtext = f"Süt Endeksi Yatay | Avustralya-Yeni Zelanda 2Y Farkı: {au_nz_delta:+.1f} bps"
    else:
        nzdcad_subtext = f"Küresel Süt Endeksi: %{dairy_roc:+.1f} | Petrol: %{brent_roc:+.1f}"

    # SOL radar notu
    if cross_data_quality.get("status") == "UNAVAILABLE":
        sol_subtext = "Göreli değer verisi eksik; yönlü SOL kapısı devre dışı."
    elif sol_4h_broken:
        sol_subtext = f"SOL/BTC: %{sol_btc_roc:+.2f} | 🛑 4 Saatlik Dip Kırıldı (Veto)"
    else:
        sol_subtext = f"SOL/BTC 5 Günlük İvme: %{sol_btc_roc:+.2f} | Kripto Yüksek Beta"

    # 8-Faktör Kripto Sermaye Akışı & Sektör Rotasyonu
    crypto_rot = (
        metrics.get("crypto_rotation")
        if isinstance(metrics.get("crypto_rotation"), dict) and metrics.get("crypto_rotation")
        else metrics.get("crypto_rotation_analysis")
        if isinstance(metrics.get("crypto_rotation_analysis"), dict) and metrics.get("crypto_rotation_analysis")
        else deterministic.get("crypto_rotation_analysis")
        if isinstance(deterministic.get("crypto_rotation_analysis"), dict) and deterministic.get("crypto_rotation_analysis")
        else regime_st.get("crypto_rotation", {})
        if isinstance(regime_st.get("crypto_rotation"), dict)
        else {}
    )
    crypto_rot_block = ""
    if crypto_rot and crypto_rot.get("status") in ("AVAILABLE", "OK"):
        rot_dir = str(crypto_rot.get("target_macro_direction", "")).upper()
        btcd_info = crypto_rot.get("btc_dominance_panel", {})
        bell_info = crypto_rot.get("bellwether_ratios", {})
        inflow_layers = crypto_rot.get("active_inflow_layers", [])
        max_layer = max(inflow_layers) if inflow_layers else 0
        sec_map = crypto_rot.get("sector_breadth", {})
        lead_sec_name = "BELİRSİZ"
        lead_sec_info = {}

        if rot_dir == "SHORT":
            rot_dir_badge = "🔴 SADECE SATIŞ (Göreli Zayıflık ve Sermaye Çıkışı Rotasyonu)"
            if sec_map:
                lead_sec_name, lead_sec_info = max(
                    sec_map.items(),
                    key=lambda kv: (
                        kv[1].get("short_breadth_ratio", 0.0),
                        -float(kv[1].get("avg_rs_vs_btc_24h_pct", 99.0)),
                    ),
                )
            breadth_str = (
                f"%{lead_sec_info.get('short_breadth_ratio', 0.0) * 100:.0f} "
                f"({len(lead_sec_info.get('underperforming_coins', []))}/{lead_sec_info.get('member_count', 0)} Coin BTC'den Zayıf | "
                f"Ort. ALT/BTC 24s: %{_fmt(lead_sec_info.get('avg_rs_vs_btc_24h_pct'), '+.2f')} | "
                f"Ort. Bağıl Hacim: {lead_sec_info.get('avg_rvol', 1.0):.2f}x)"
                if lead_sec_info
                else "Veri Yok"
            )
            sector_label = "En Zayıf Sektör (Satış Genişliği)"
        else:
            if rot_dir == "LONG":
                rot_dir_badge = "🟢 SADECE ALIM (Göreli Güç ve Organik Sermaye Girişi Rotasyonu)"
            elif rot_dir == "DEFENSIVE_HOLD":
                rot_dir_badge = "🛡️ SAVUNMA / BEKLEMEDE (Sermaye Koruma — Altcoin Taraması Kapalı)"
            else:
                rot_dir_badge = "🟡 YATAY BANT / YÖNSÜZ (Altcoin SMC Taraması Beklemede)"
            if sec_map:
                lead_sec_name, lead_sec_info = max(
                    sec_map.items(),
                    key=lambda kv: (
                        kv[1].get("long_breadth_ratio", 0.0),
                        float(kv[1].get("avg_rs_vs_btc_24h_pct", -99.0)),
                    ),
                )
            breadth_str = (
                f"%{lead_sec_info.get('long_breadth_ratio', 0.0) * 100:.0f} "
                f"({len(lead_sec_info.get('outperforming_coins', []))}/{lead_sec_info.get('member_count', 0)} Coin BTC'den Güçlü | "
                f"Ort. ALT/BTC 24s: %{_fmt(lead_sec_info.get('avg_rs_vs_btc_24h_pct'), '+.2f')} | "
                f"Ort. Bağıl Hacim: {lead_sec_info.get('avg_rvol', 1.0):.2f}x)"
                if lead_sec_info
                else "Veri Yok"
            )
            sector_label = "Lider Sektör (Alım Genişliği)"

        lead_sec_tr = SECTOR_TR_MAP.get(lead_sec_name, lead_sec_name)
        raw_dom_regime = str(btcd_info.get("dominance_regime", "NEUTRAL_DOMINANCE"))
        dom_regime_tr = DOMINANCE_TR_MAP.get(raw_dom_regime, raw_dom_regime)
        inflow_layers_str = ", ".join(str(x) for x in inflow_layers) if inflow_layers else "Yok"

        smc_targets = crypto_rot.get("on_demand_smc_targets", [])
        top_cands = crypto_rot.get("top_rotation_candidates", [])
        if smc_targets:
            target_parts = []
            for t in smc_targets:
                if isinstance(t, dict):
                    sym_label = html.escape(str(t.get("smc_symbol") or t.get("coin", "")))
                    sc_val = t.get("rotation_score", 0)
                    g_val = translate_gate_short_tr(t.get("rotation_gate", ""))
                    rs_val = _fmt(t.get("rs_vs_btc_24h_pct"), "+.2f")
                    rv_val = _fmt(t.get("effective_rvol"), ".2f")
                    target_parts.append(
                        f"<b>{sym_label}</b> ({sc_val}/100 - {g_val} | ALT/BTC 24s: %{rs_val} | Hacim: {rv_val}x)"
                    )
                else:
                    target_parts.append(f"<b>{html.escape(str(t))}</b>")
            targets_str = ", ".join(target_parts)
            smc_target_line = f"🎯 <b>Anlık SMC Hedefleri (≥65 Puan):</b> {targets_str}"
        elif top_cands:
            watch_items = []
            for tc in top_cands[:3]:
                sym_c = html.escape(str(tc.get("smc_symbol") or tc.get("coin", "")))
                sc_c = tc.get("active_rotation_score", 0)
                gate_c = translate_gate_short_tr(tc.get("rotation_gate", "NEUTRAL_RANGE"))
                watch_items.append(f"{sym_c} ({sc_c}/100 - {gate_c})")
            smc_target_line = f"⏸️ <b>Anlık SMC Taraması:</b> Eşik (≥65) geçilmedi | İzleme: {', '.join(watch_items)}"
        else:
            smc_target_line = "⏸️ <b>Anlık SMC Taraması:</b> Aktif rotasyon adayı yok"

        approved_list = (
            crypto_rot.get("approved_short_symbols", [])
            if rot_dir == "SHORT"
            else crypto_rot.get("approved_long_symbols", [])
        )
        approved_line = ""
        if approved_list:
            dir_tag = "Sadece Satış" if rot_dir == "SHORT" else "Sadece Alım"
            approved_preview = ", ".join(html.escape(str(s)) for s in approved_list[:8])
            extra_cnt = f" (+{len(approved_list) - 8} diğer)" if len(approved_list) > 8 else ""
            approved_line = f"\n• <b>Rotasyon Onaylı Havuz ({dir_tag} - {len(approved_list)} Coin):</b> {approved_preview}{extra_cnt}"

        vetoed_map = crypto_rot.get("vetoed_symbols", {})
        veto_line = ""
        if isinstance(vetoed_map, dict) and vetoed_map:
            veto_keys = ", ".join(html.escape(str(k)) for k in list(vetoed_map.keys())[:5])
            shield_name = "Açığa Satış Sıkıştırması Kalkanı (Ters Güç Vetosu)" if rot_dir == "SHORT" else "Sahte Yükseliş / Kaldıraç Vetosu"
            veto_line = f"\n• 🛡️ <b>{shield_name}:</b> {veto_keys} (İşleme Kapalı)"
        elif rot_dir == "SHORT":
            veto_line = "\n• 🛡️ <b>Açığa Satış Sıkıştırması Kalkanı:</b> Piyasaya aykırı güçlenen coin yok; satış baskısı genele yayılıyor."

        meme_warn_line = ""
        if crypto_rot.get("meme_froth_warning"):
            meme_warn_line = "\n  └ ⚠️ <b>Geç Döngü Köpük Uyarısı:</b> Meme sektörü aşırı ısındı (Ana katman liderleri eşlik etmiyor)!"

        crypto_rot_block = f"""
🔄 <b>KRİPTO SERMAYE AKIŞI & 8-FAKTÖR ALTCOIN ROTASYONU:</b>
• <b>Makro Altcoin Rotasyon Yönü:</b> {rot_dir_badge}
• <b>BTC Hakimiyeti (BTC.D):</b> %{_fmt(btcd_info.get('btc_dominance_pct'), '.2f')} (24s Değişim: %{_fmt(btcd_info.get('btcdom_change_24h_pct'), '+.2f')} → {html.escape(dom_regime_tr, quote=False)})
• <b>Liderlik Çiftleri:</b> ETH/BTC 24s: %{_fmt(bell_info.get('eth_btc_24h_pct'), '+.2f')} | SOL/ETH 24s: %{_fmt(bell_info.get('sol_eth_24h_pct'), '+.2f')} | SUI/SOL 24s: %{_fmt(bell_info.get('sui_sol_24h_pct'), '+.2f')}
• <b>Katman Akışı:</b> Katman {max_layer} (Pozitif Giriş Katmanları: {html.escape(inflow_layers_str, quote=False)})
• <b>{sector_label}:</b> {html.escape(lead_sec_tr, quote=False)} — {breadth_str}{meme_warn_line}
• {smc_target_line}{approved_line}{veto_line}
"""

    # Kırmızı Bülten Devre Kesicisi
    event_freeze_active = regime_st.get("event_freeze_active", False)
    active_event_info = regime_st.get("active_event_info", "")
    event_freeze_banner = ""
    if event_freeze_active:
        event_freeze_banner = f"\n🛑 <b>KIRMIZI BÜLTEN DEVRE KESİCİSİ (DEVREDE):</b>\n└ ⚠️ <i>{html.escape(str(active_event_info), quote=False)}</i> nedeniyle tüm yeni girişler donduruldu (±15 dk haber koruması)!\n"

    # Rasyonel (Baş Stratejist Raporu)
    raw_rat = sanitize_unverified_price_levels(html.unescape(strat.get("macro_rationale", "").strip()))
    rationale = html.escape(raw_rat, quote=False) if raw_rat else "Deterministik makro göstergeler doğrultusunda kurumsal risk disiplini korunmaktadır."

    # Haber Takvimi Bölümü (%100 Türkçe Başlık, TSİ Saat ve Ülke Çevirili)
    news_lines = []
    if upcoming_events:
        tsi_tz = datetime.timezone(datetime.timedelta(hours=3))
        today_tsi = datetime.datetime.now(tsi_tz).date()
        filtered_events = []
        for ev in upcoming_events:
            raw_dt_str = str(ev.get("time") or ev.get("event_time_utc") or ev.get("date") or "").strip()
            parsed_tsi = None
            if raw_dt_str and "T" in raw_dt_str:
                try:
                    dt_obj = datetime.datetime.fromisoformat(raw_dt_str.replace("Z", "+00:00"))
                    if dt_obj.tzinfo is not None:
                        parsed_tsi = dt_obj.astimezone(tsi_tz)
                except Exception:
                    parsed_tsi = None
            if parsed_tsi is not None and parsed_tsi.date() < today_tsi:
                continue
            filtered_events.append((ev, parsed_tsi, raw_dt_str))

        for ev, parsed_tsi, raw_dt_str in filtered_events[:5]:
            if parsed_tsi is not None:
                t_str = parsed_tsi.strftime("%d.%m %H:%M") if parsed_tsi.date() != today_tsi else parsed_tsi.strftime("%H:%M")
            elif raw_dt_str and ":" in raw_dt_str:
                t_str = html.escape(raw_dt_str)
            else:
                t_str = "Gün İçi"
            raw_title = str(ev.get("title", ""))
            title_tr = html.escape(translate_calendar_title_tr(raw_title))
            raw_country = str(ev.get("country", "")).upper()
            country_tr = html.escape(COUNTRY_TR_MAP.get(raw_country, raw_country))
            impact = str(ev.get("impact", "")).upper()
            is_red = impact == "HIGH" or any(kw in raw_title.upper() for kw in ["CPI", "NFP", "FOMC", "RATE", "PAYROLL"])
            badge = " <i>[±15 dk Koruma]</i>" if is_red else ""
            news_lines.append(f"  • <b>{t_str}</b> [{country_tr}] {title_tr}{badge}")

    news_block = "\n".join(news_lines) if news_lines else "  • <i>Bugün için yüksek etkili kritik ekonomik veri bulunmuyor.</i>"

    # 3 Zaman Ufku Stratejisi
    horizon_strategy = build_three_horizon_strategy(
        strat,
        gates,
        risk_score,
        capital_pres,
        tot,
        risk_multiplier=risk_multiplier,
        metrics=metrics,
    )

    # Brent Petrol Fiyatı
    brent_val = (
        metrics.get("brent_level")
        if metrics.get("brent_level") is not None
        else tot.get("brent_level")
        if tot.get("brent_level") is not None
        else (
            pipeline_result.get("raw_market", {}).get("BRENT", {}).get("value")
            if isinstance(pipeline_result.get("raw_market", {}).get("BRENT"), dict)
            else None
        )
    )

    nfp_val = cycle.get("nfp_value")
    nfp_display = f"{_fmt(nfp_val, '.1f')} Bin" if isinstance(nfp_val, (int, float)) else "Takvimde Yok"

    infl_panel = economic_panel.get("inflation_regime", {})
    growth_panel = economic_panel.get("growth_regime", {})
    labor_panel = economic_panel.get("labor_regime", {})
    infl_sig_tr = SIGNAL_TR_MAP.get(str(infl_panel.get("signal", "UNAVAILABLE")), str(infl_panel.get("signal", "Veri Yok")))
    growth_sig_tr = SIGNAL_TR_MAP.get(str(growth_panel.get("signal", "UNAVAILABLE")), str(growth_panel.get("signal", "Veri Yok")))
    labor_sig_tr = SIGNAL_TR_MAP.get(str(labor_panel.get("signal", "UNAVAILABLE")), str(labor_panel.get("signal", "Veri Yok")))

    raw_mkt_vs_pol = str(economic_panel.get("policy_regime", {}).get("market_vs_policy", "UNAVAILABLE"))
    mkt_vs_pol_tr = POLICY_PATH_TR_MAP.get(raw_mkt_vs_pol, raw_mkt_vs_pol)

    us02_cons_tr = CONSISTENCY_TR_MAP.get(str(treasury_consistency.get("US02Y", {}).get("status", "UNAVAILABLE")), "Veri Yok")
    us10_cons_tr = CONSISTENCY_TR_MAP.get(str(treasury_consistency.get("US10Y", {}).get("status", "UNAVAILABLE")), "Veri Yok")

    cg_sig_tr = html.escape(clean_metric_label_tr(cg.get("momentum_signal", "VERİ YOK")))
    credit_stress_tr = html.escape(clean_metric_label_tr(credit.get("stress_level", "VERİ YOK")))
    nfci_regime_tr = html.escape(clean_metric_label_tr(nfci.get("regime", "VERİ YOK")))
    gold_pressure_tr = html.escape(clean_metric_label_tr(ry.get("pressure_on_gold", "VERİ YOK")))
    dxy_regime_tr = html.escape(clean_metric_label_tr(dxy_t.get("momentum_regime", "VERİ YOK")))
    uk_src_tr = html.escape(translate_source_tr(uk_policy.get("source", "VERİ YOK")))
    ca_src_tr = html.escape(translate_source_tr(canada_policy.get("source", "VERİ YOK")))

    euro_policy_line = ""
    if euro_macro.get("ecb_deposit_rate_pct") is not None:
        euro_policy_line = (
            f"\n  └ Euro Bölgesi (EUR): Mevduat Faizi %{_fmt(euro_macro.get('ecb_deposit_rate_pct'), '.2f')} | "
            f"Euro TÜFE (HICP): %{_fmt(euro_macro.get('hicp_yoy_pct'), '.2f')} | "
            f"ABD-Avrupa Faiz Farkı: {_fmt(euro_macro.get('us_minus_ecb_policy_spread_bps'), '+.1f')} bps"
        )

    japan_swiss_lines = ""
    if japan_policy.get("policy_rate_pct") is not None or japan_policy.get("jgb_2y_yield_pct") is not None:
        japan_swiss_lines += (
            f"\n  └ Japonya (JPY): BOJ Faizi %{_fmt(japan_policy.get('policy_rate_pct'), '.2f')} | "
            f"JGB 2Y: %{_fmt(japan_policy.get('jgb_2y_yield_pct'), '.2f')} | "
            f"JGB 10Y: %{_fmt(japan_policy.get('jgb_10y_yield_pct'), '.2f')}"
        )
    if swiss_policy.get("policy_rate_pct") is not None or swiss_policy.get("saron_rate_pct") is not None:
        japan_swiss_lines += (
            f"\n  └ İsviçre (CHF): SNB Politika Faizi %{_fmt(swiss_policy.get('policy_rate_pct'), '.2f')} | "
            f"SARON: %{_fmt(swiss_policy.get('saron_rate_pct'), '.2f')}"
        )

    ff_curve_line = ""
    if ff_curve.get("status") == "AVAILABLE":
        ff_dir_map = {
            "PRICING_EASING_CYCLE": "İndirim Döngüsü Fiyatlanıyor",
            "PRICING_RATE_HIKES": "Faiz Artışı Fiyatlanıyor",
            "FLAT_POLICY_HOLD": "Yatay / Sabit Beklenti",
        }
        ff_dir_tr = ff_dir_map.get(str(ff_curve.get("curve_direction", "")), str(ff_curve.get("curve_direction", "")))
        ff_curve_line = (
            f"\n  └ Çok Vadeli Fed Eğrisi ({html.escape(str(ff_curve.get('front_contract', '')))} → {html.escape(str(ff_curve.get('terminal_contract', '')))}): "
            f"%{_fmt(ff_curve.get('front_implied_rate_pct'), '.2f')} → %{_fmt(ff_curve.get('terminal_implied_rate_pct'), '.2f')} "
            f"(Eğim: {_fmt(ff_curve.get('curve_slope_bps'), '+.1f')} bps | {html.escape(ff_dir_tr)})"
        )

    china_line = ""
    if cg.get("usdcnh_level") is not None:
        china_line = (
            f"\n  └ Yalın Bakır 4H: %{_fmt(cg.get('copper_roc_4w_pct'), '+.2f')} | "
            f"Çin Yuanı (USDCNH): {_fmt(cg.get('usdcnh_level'), '.4f')} (4H: %{_fmt(cg.get('usdcnh_roc_4w_pct'), '+.2f')}) → "
            f"{html.escape(str(cg.get('china_impulse_state', 'Dengeli')))}"
        )

    move_line = ""
    if bond_vol.get("status") == "AVAILABLE":
        move_line = (
            f"\n  └ Tahvil Oynaklık Endeksi (MOVE): {_fmt(bond_vol.get('move_level'), '.2f')} "
            f"(1G: %{_fmt(bond_vol.get('move_delta_1d_pct'), '+.1f')} → {html.escape(str(bond_vol.get('regime', '')))})"
        )

    t5yifr_line = ""
    if infl_exp_panel.get("status") == "COMPLETE":
        t5y_sig_map = {
            "ANCHORED": "Çıpalanmış / Dengeli",
            "UNANCHORED_INFLATION_RISK": "Çıpa Bozulma Riski (Yüksek Beklenti)",
            "DISINFLATIONARY_COOLING": "Dezenflasyonist Soğuma",
        }
        t5y_sig_tr = t5y_sig_map.get(str(infl_exp_panel.get("signal", "")), str(infl_exp_panel.get("signal", "")))
        t5yifr_line = (
            f"\n  └ 5Y5Y İleri Enflasyon Beklentisi (T5YIFR): %{_fmt(infl_exp_panel.get('forward_5y5y_inflation_pct'), '.2f')} "
            f"({html.escape(t5y_sig_tr)})"
        )

    surprise_mom_line = ""
    if surprise_mom.get("sample_count", 0) > 0:
        sm_reg_map = {
            "RESILIENT_SURPRISE": "Beklentilerin Üzerinde Güçlü Seri",
            "DISAPPOINTMENT": "Beklentilerin Altında Zayıf Seri",
            "NEUTRAL": "Dengeli / Karışık",
        }
        sm_tr = sm_reg_map.get(str(surprise_mom.get("regime", "")), str(surprise_mom.get("regime", "")))
        surprise_mom_line = (
            f"\n  └ 14G Ekonomik Sürpriz İvmesi: { _fmt(surprise_mom.get('surprise_momentum_score'), '+.2f') } Z "
            f"({surprise_mom.get('sample_count')} veri → {html.escape(sm_tr)})"
        )

    cot_block = ""
    if cftc_cot.get("status") == "AVAILABLE":
        crowded = cftc_cot.get("crowded_warnings") or []
        if crowded:
            cot_items = "\n".join(f"  └ ⚠️ {html.escape(str(w))}" for w in crowded[:4])
            cot_block = (
                f"\n📊 <b>CFTC COT KURUMSAL POZİSYONLANMA (Tarih: {html.escape(str(cftc_cot.get('latest_report_date', '')))}):</b>\n"
                f"{cot_items}\n"
            )
        else:
            cot_block = (
                f"\n📊 <b>CFTC COT KURUMSAL POZİSYONLANMA (Tarih: {html.escape(str(cftc_cot.get('latest_report_date', '')))}):</b>\n"
                "  └ ✅ Majör FX, Altın, SPX ve BTC kontratlarında aşırı kalabalıklaşma (|Z| ≥ 2.0) yok.\n"
            )

    # HTML Bülteni Derle (%100 Türkçe)
    msg = f"""🌺 <b>BEGONYA | GÜNLÜK SABAH MAKRO BÜLTENİ</b>
📅 <i>{now_str} (TSİ)</i>
━━━━━━━━━━━━━━━━━━━━━━━━━━{event_freeze_banner}
🏛️ <b>MAKRO PİYASA REJİMİ:</b>
• <b>Döngü Teşhisi:</b> {regime}
• <b>Deterministik Risk Durumu:</b> {risk_icon}
• <b>T-0 Anlık Piyasa Stresi:</b> {stress_status}
• <b>Deterministik Risk Çarpanı:</b> <b>{risk_multiplier}x</b>

📊 <b>KURUMSAL MAKRO GÖSTERGELER VE MATRİS:</b>
• <b>1. İktisadi Büyüme ve Sanayi:</b>
  └ Bakır/Altın Rasyosu: {_fmt(cg.get('current_ratio'), '.3f')} (4 Haftalık İvme: %{_fmt(cg.get('delta_4w_pct'), '.2f')} → {cg_sig_tr}){china_line}
  └ İstihdam Piyasası: İşsizlik %{_fmt(cycle.get('unemployment_rate'), '.2f')} | Tarım Dışı İstihdam: {nfp_display} | Aylık İstihdam Değişimi: {_fmt(cycle.get('payroll_change_mom_k'), '+.1f')} Bin | Haftalık İşsizlik Başvuruları: {_fmt(claims.get('initial_claims_k'), '.1f')} Bin{surprise_mom_line}
• <b>2. Kredi ve Şirket Temerrüt Riski:</b>
  └ Yüksek Getirili Şirket Tahvil Makası (HY OAS): %{_fmt(credit.get('hy_oas_spread_pct'), '.2f')} ({credit_stress_tr})
  └ Canlı Kredi Oranı (HYG/LQD): {_fmt(t0_stress.get('hyg_lqd_ratio'), '.4f')} (anlık kredi ayrışma göstergesi)
  └ Chicago Fed Finansal Koşullar Endeksi (NFCI): {_fmt(nfci.get('nfci_value'), '.2f')} ({nfci_regime_tr}){move_line}
• <b>3. Reel Faizler, Para ve Likidite:</b>
  └ Getiri Eğrisi: {html.escape(yc_regime_tr)} ({_fmt(yc.get('spread_bps'), '.1f')} bps)
  └ Transatlantik Faiz Üstünlüğü (ABD 10Y - Almanya 10Y): +{_fmt(transatlantic.get('spread_bps'), '.1f')} bps
  └ 10 Yıllık Reel Getiri (TIPS): %{_fmt(ry.get('real_yield_pct'), '.2f')} ({gold_pressure_tr})
  └ Fed Net Likiditesi: {_fmt(liq_dyn.get('current_net_liquidity_billion'), ',.1f')} Milyar $ (4 Haftalık Değişim: {_fmt(liq_dyn.get('delta_liquidity_billion'), '+,.1f')} Milyar $)
  └ Dolar Endeksi (DXY): {_fmt(dxy_t.get('level'), '.2f')} ({dxy_regime_tr})
• <b>4. Enerji Şoku ve Dış Ticaret Hadleri:</b>
  └ Brent Petrol: ${_fmt(brent_val, '.1f')} (Euro Bölgesi Enerji Faturası Cezası: {'⚠️ AKTİF' if tot.get('eurusd_energy_penalty') else 'YOK'})
• <b>5. Enflasyon ve Reel Aktivite:</b>
  └ ABD TÜFE: %{_fmt(infl_panel.get("cpi_yoy_pct"), ".2f")} | Çekirdek TÜFE: %{_fmt(infl_panel.get("core_cpi_yoy_pct"), ".2f")} | PCE: %{_fmt(infl_panel.get("pce_yoy_pct"), ".2f")} | Çekirdek PCE: %{_fmt(infl_panel.get("core_pce_yoy_pct"), ".2f")}
  └ Enflasyon Eğilimi: {html.escape(infl_sig_tr)} | Büyüme: {html.escape(growth_sig_tr)} | İşgücü: {html.escape(labor_sig_tr)}{t5yifr_line}
• <b>6. Merkez Bankası Politika Beklentileri:</b>
  └ Fed Efektif Faizi: %{_fmt(policy_panel.get("effective_policy_rate", {}).get("dff_pct"), ".2f")} | Gecelik Teminatlı Faiz (SOFR): %{_fmt(policy_panel.get("effective_policy_rate", {}).get("sofr_pct"), ".2f")}
  └ ABD 2Y - Politika Faizi Farkı: {_fmt(economic_panel.get("rate_curve_regime", {}).get("two_year_minus_dff_bps"), "+.1f")} bps | Fiyatlama: {html.escape(mkt_vs_pol_tr)}{ff_curve_line}
  └ İngiltere (GBP): Politika Faizi %{_fmt(uk_policy.get("bank_rate_pct"), ".2f")} | ABD-İngiltere Farkı: {_fmt(uk_policy.get("us_minus_uk_policy_spread_bps"), "+.1f")} bps | Kaynak: {uk_src_tr}
  └ Kanada (CAD): Politika Faizi %{_fmt(canada_policy.get("policy_rate_pct"), ".2f")} | ABD-Kanada Farkı: {_fmt(canada_policy.get("us_minus_ca_policy_spread_bps"), "+.1f")} bps | Kaynak: {ca_src_tr}{euro_policy_line}{japan_swiss_lines}

💵 <b>DOĞRULANMIŞ GÜNCEL FİYAT ÖZETİ:</b>
{price_snapshot("GOLD", "Altın (XAUUSD)")}
{price_snapshot("BTC", "Bitcoin (BTCUSD)")}
{price_snapshot("DXY", "Dolar Endeksi (DXY)")}
{price_snapshot("BRENT", "Brent Petrol")}
{price_snapshot("SPX", "S&P 500 (SPX)")}
  └ Tahvil Veri Tutarlılığı: ABD 2Y {html.escape(us02_cons_tr)} | ABD 10Y {html.escape(us10_cons_tr)}

🛡️ <b>GÜNÜN İŞLEM KAPILARI:</b>
└ Kapı Kaynağı: <b>{html.escape(gate_source_tr)}</b>
• <b>Altın (XAUUSD) :</b> {xau_gate}
• <b>Bitcoin (BTCUSD):</b> {btc_gate}
• <b>Euro (EURUSD)  :</b> {eur_gate}
• <b>Endeks (SPX/NAS):</b> {spx_gate}
{evidence_line("XAUUSD", "Altın Kanıt Dengesi")}
{evidence_line("BTC", "Bitcoin Kanıt Dengesi")}
{evidence_line("EURUSD", "Euro Kanıt Dengesi")}

💵 <b>GÜNÜN DOLAR MAJÖRLERİ RADARI:</b>
• <b>USDJPY :</b> {usdjpy_gate} <i>(Taşıma Ticareti Çözülmesi ve ABD 2Y Getirisi)</i>
• <b>GBPUSD :</b> {gbpusd_gate} <i>(İngiltere-ABD 2Y Faiz Farkı 5G Değişim: {gb_spread_delta:+.1f} bps)</i>
• <b>USDCAD :</b> {usdcad_gate} <i>(Kanada-ABD 2Y Değişim: {ca_spread_delta:+.1f} bps | Petrol: %{brent_roc:+.1f})</i>
• <b>USDCHF :</b> {usdchf_gate} <i>(Dolar Faiz Avantajı ve Güvenli Liman Talebi)</i>
• <b>AUDUSD :</b> {audusd_gate} <i>(Bakır/Demir İvmesi ve Dolar Getirisi)</i>
• <b>NZDUSD :</b> {nzdusd_gate} <i>(Küresel Süt Endeksi: %{dairy_roc:+.1f} ve Dolar Getirisi)</i>

🌐 <b>GÜNÜN ÇAPRAZ KUR VE GÖRELİ DEĞER RADARI:</b>
• <b>AUDCAD :</b> {audcad_gate} <i>(Avustralya-Kanada 2Y Farkı: {au_ca_spread:+.1f} bps | Sanayi Metali ve Petrol)</i>
• <b>CADJPY :</b> {cadjpy_gate} <i>(Petrol 20G Değişim: %{brent_roc:+.1f} | Kanada 2Y Değişim: {ca_spread_delta:+.1f} bps)</i>
• <b>NZDCAD :</b> {nzdcad_gate} <i>({nzdcad_subtext})</i>
• <b>EURGBP :</b> {eurgbp_gate} <i>(Euro Enerji Faturası ve Transatlantik Faiz Farkı)</i>
• <b>GBPJPY :</b> {gbpjpy_gate} <i>(İngiltere Faiz Avantajı ve Taşıma Ticareti İştahı)</i>
• <b>SOL/USD :</b> {sol_gate} <i>({sol_subtext})</i>
{crypto_rot_block}{cot_block}
⚠️ <b>BUGÜNKÜ KRİTİK HABER TAKVİMİ:</b>
{news_block}

📝 <b>BAŞ STRATEJİST RAPORU:</b>
<i>"{rationale}"</i>

━━━━━━━━━━━━━━━━━━━━━━━━━━
💡 <b>EYLEM PLANI (BUGÜN / BU HAFTA / BU AY):</b>
{horizon_strategy}
━━━━━━━━━━━━━━━━━━━━━━━━━━
🌺 <i>Begonya Kurumsal Makro Rejim ve Akıllı Para (SMC) Hibrit Motoru</i>
"""
    return msg
