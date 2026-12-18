import re, json

with open('benchmark/BEGONYA_BENCHMARK_JOURNAL.md', 'r', encoding='utf-8') as f:
    text = f.read()

entries = re.split(r'\n###\s+(\d+)\.\s*\[', text)
records = []
for i in range(1, len(entries), 2):
    num = int(entries[i])
    body = entries[i+1]
    header = body.split('\n')[0]
    records.append((num, header, body))

print(f"Total records parsed: {len(records)}")

user_stats = {
    'total_signals': len(records),
    'entered': 0,
    'averted': 0,
    'pending': 0,
    'wins': 0,
    'losses': 0,
    'be_wins': 0,
    'full_tps': 0,
    'total_r': 0.0,
    'total_pnl': 0.0,
    'details': []
}

for num, header, body in records:
    cat = 'UNKNOWN'
    r_val = 0.0
    pnl_val = 0.0
    
    # Check for averted/pas
    if any(k in header for k in ['PAS GEÇİLDİ', 'AVERTED LOSS', 'RETEST VERMEDİ', 'ENGELLENEN ZARAR']):
        if 'RETEST VERMEDİ' in header and num == 52:
            cat = 'PENDING'
            user_stats['pending'] += 1
        else:
            cat = 'AVERTED'
            user_stats['averted'] += 1
    elif any(k in header for k in ['KÂR KORUNDU', 'BE KORUNDU', 'BE / KÂR', 'KISMİ TP']):
        cat = 'BE_WIN'
        user_stats['entered'] += 1
        user_stats['wins'] += 1
        user_stats['be_wins'] += 1
        r_val = 0.50
        pnl_val = 300.0
    elif any(k in header for k in ['TAM KAPANDI', 'TP (', 'BÜYÜK HEDEF TP', 'TAM TP', '✅ TP']):
        cat = 'FULL_TP'
        user_stats['entered'] += 1
        user_stats['wins'] += 1
        user_stats['full_tps'] += 1
    elif 'STOP' in header:
        cat = 'LOSS'
        user_stats['entered'] += 1
        user_stats['losses'] += 1
    
    # check body for exact realized R and PnL
    m_r = re.search(r'Gerçekleşen R:\**\s*([+-]?[0-9\.]+)\s*R', body)
    if m_r:
        r_val = float(m_r.group(1))
    elif cat == 'LOSS':
        m_stop_r = re.search(r'-([0-9\.]+)\s*R', header)
        r_val = -float(m_stop_r.group(1)) if m_stop_r else -1.0
    elif cat == 'FULL_TP':
        m_tp_r = re.search(r'\+([0-9\.]+)\s*R', header)
        r_val = float(m_tp_r.group(1)) if m_tp_r else 2.0

    m_pnl = re.search(r'Finansal Getiri:\**\s*([+-]?[0-9,]+(?:\.[0-9]+)?)\s*\$', body)
    if m_pnl:
        pnl_val = float(m_pnl.group(1).replace(',', ''))
    else:
        m_hdr_pnl = re.search(r'([+-][0-9,]+(?:\.[0-9]+)?)\s*\$', header)
        if m_hdr_pnl:
            pnl_val = float(m_hdr_pnl.group(1).replace(',', ''))

    user_stats['total_r'] += r_val
    user_stats['total_pnl'] += pnl_val
    user_stats['details'].append({
        'num': num,
        'header': header,
        'cat': cat,
        'r': r_val,
        'pnl': pnl_val
    })

print("=== KULLANICI METRİKLERİ (TÜM 60 SİNYAL) ===")
print(f"Toplam Sinyal: {user_stats['total_signals']}")
print(f"İşleme Girilen: {user_stats['entered']}")
print(f"Pas Geçilen (Averted Loss): {user_stats['averted']}")
print(f"Bekleyen: {user_stats['pending']}")
print(f"Kazanan İşlem: {user_stats['wins']} (Tam TP: {user_stats['full_tps']}, 1R Kısmi/BE: {user_stats['be_wins']})")
print(f"Kaybeden İşlem (Stop): {user_stats['losses']}")
wr = (user_stats['wins'] / user_stats['entered']) * 100 if user_stats['entered'] > 0 else 0
print(f"Win Rate (Kapalı İşlemlerde): %{wr:.2f}")
all_wr = (user_stats['wins'] / user_stats['total_signals']) * 100
print(f"Win Rate (Tüm Sinyallerde): %{all_wr:.2f}")
print(f"Toplam Realize Net R: {user_stats['total_r']:+.2f} R")
print(f"Toplam Realize Net PnL: ${user_stats['total_pnl']:+,.2f}")

# Period 2 (Son 1 Ay / 5 Ekim - 18 Kasım / Kayıt 39 - 60)
p2_records = [d for d in user_stats['details'] if d['num'] >= 39]
p2_entered = [d for d in p2_records if d['cat'] in ['FULL_TP', 'BE_WIN', 'LOSS']]
p2_wins = [d for d in p2_entered if d['cat'] in ['FULL_TP', 'BE_WIN']]
p2_losses = [d for d in p2_entered if d['cat'] == 'LOSS']
p2_averted = [d for d in p2_records if d['cat'] == 'AVERTED']
p2_pending = [d for d in p2_records if d['cat'] == 'PENDING']
p2_r = sum(d['r'] for d in p2_records)
p2_pnl = sum(d['pnl'] for d in p2_records)
p2_wr = (len(p2_wins) / len(p2_entered)) * 100 if p2_entered else 0

print("\n=== KULLANICI METRİKLERİ (SON 1 AY: 5 EKİM - 18 KASIM / 22 SİNYAL) ===")
print(f"Dönem Sinyal Sayısı: {len(p2_records)}")
print(f"İşleme Girilen: {len(p2_entered)}")
print(f"Pas Geçilen (Averted Loss): {len(p2_averted)}")
print(f"Bekleyen: {len(p2_pending)}")
print(f"Kazanan İşlem: {len(p2_wins)}")
print(f"Kaybeden İşlem: {len(p2_losses)}")
print(f"Dönem Win Rate: %{p2_wr:.2f}")
print(f"Dönem Net R: {p2_r:+.2f} R")
print(f"Dönem Net PnL: ${p2_pnl:+,.2f}")
