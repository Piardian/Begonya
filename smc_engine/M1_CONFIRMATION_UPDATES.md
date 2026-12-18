# 1M teyit akışı, HTF P/D yönlendirmesi, haber kalkanı, korelasyon ve karantina — Kasım 2026

Bu doküman TP/SL analiz raporundaki maddelerin (4. madde, yani kısmi kâr + BE otomasyonu, hariç) uygulamasını özetler. Kullanıcının kararı **hiçbir filtrenin gevşetilmemesi** yönündeydi. Bu yüzden aşağıdaki değişikliklerin hepsi ya yeni bir bildirim aşaması ekliyor ya da mevcut akışı sıkılaştırıyor.

## Akış

1. **15M kurulum kartı:** Mevcut pipeline ve filtreler aynen korunur. Kart gönderildikten sonra kurulum `M1ConfirmationWatcher` takibine `FOLLOW_UP` modunda alınır.
2. **HTF P/D ters (A2 kararı):** 4H veya 1H premium/discount işlem yönüne tersse 15M kartı **gönderilmez**. Kurulum `CONFIRMATION_ONLY` olarak takibe alınır. Kullanıcıya yalnızca 1M teyidi gelirse ve **0.5x risk** ile bildirilir.
3. **1M teyidi:** Kapanmış 1M mumlarında sırasıyla kutu teması → 1M sweep → displacement/CHoCH → 1M FVG aranır (`src/executionStateMachine1m.ts`).
   - Giriş: 1M FVG'nin %50 seviyesi.
   - Stop: sweep fitilinin ötesi + `max(1.5 pip, spread×1.5)`.
   - Hedef: 15M planının ana hedefi (karşı bölgenin önüne sınırlanmış).
4. **Giriş bildirimi** yalnızca aşağıdaki koşulların hepsi sağlanırsa gider:
   - Net R:R ≥ 2 (spread dahil)
   - Makro kapı izin veriyor
   - Haber dondurma penceresi yok ve 30 dk içinde yüksek etkili haber yok
   - Rollover penceresi dışında
   - TSİ 21:00–06:00 dışında
   - Son 8 saatte aynı yönlü aynı para birimi pozisyonu < 2
5. **İptal notu:** `FOLLOW_UP` kurulumlarda kutu 1M teyidi vermeden kapanışla delinirse "KURULUM İPTAL" mesajı gider.
6. **Haber kalkanı:** Giriş bildirilmiş veya takip edilen `FOLLOW_UP` kurulumlarda, 30 dk içinde HIGH/CRITICAL haber varsa tek seferlik uyarı gider.
7. **Emir:** Hiçbir emir otomatik açılmaz; son karar kullanıcıdadır.

## Sembol karantinası

`npm run quarantine:refresh`, shadow ledger'dan `config/symbol_quarantine.json` dosyasını üretir. Kural:

- ≥40 çözülmüş sonuç,
- ≥15 tanesi 1M teyitli,
- teyitli alt kümede 2R beklentisi ≤ −0.10.

Karantinadaki semboller blacklist gibi taranmaz. Bir sembolü çıkarmak için dosyadan silmek yeterli.

## Ölçüm

- Takip durumu: `data/m1_confirmation_watch.json`
- Olay/sonuç kaydı: `evidence/m1_confirmation_outcomes.jsonl`

Sonuç takibinde BE kapalıdır (4. madde otomatikleştirilmedi), TP planın hedefidir.

## Convexity

`execution/symbol_mapper.py` dosyasındaki geniş prefix taraması (yanlış enstrümana eşleme riski) kaldırıldı. Artık yalnızca `GENERIC` + kısa broker son eki (`.pro`, `_i`, `m` vb.) kabul ediliyor. Fiyat uyuşmazlığı kontrolü router'da zaten mevcuttu.

## Kanıt sınırı

Bu değişikliklerin canlı TP/SL etkisi henüz ölçülmedi. Shadow verisi, 1M teyidinin kazanma oranını belirgin artırdığını gösteriyor; ancak bu bir simülasyon. Bildirim sayısı azalabilir: ters P/D kurulumlarında 15M kartı artık gitmiyor ve karantinadaki semboller taranmıyor.
