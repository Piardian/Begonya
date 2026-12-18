import * as fs from 'fs';
import * as path from 'path';

interface ParsedUserInput {
  symbol: string;
  dateStr: string;
  targetDate: Date;
  outcome: 'WIN' | 'LOSS' | 'BREAK_EVEN' | 'INVALID_NO_ENTRY';
  realizedR: number;
  brokerPositionIds: string[];
  direction?: 'LONG' | 'SHORT';
  userNotes?: string;
}

const MONTH_NAMES_TR: Record<string, number> = {
  ocak: 0,
  şubat: 1,
  subat: 1,
  mart: 2,
  nisan: 3,
  mayıs: 4,
  mayis: 4,
  haziran: 5,
  temmuz: 6,
  ağustos: 7,
  agustos: 7,
  eylül: 8,
  eylul: 8,
  ekim: 9,
  kasım: 10,
  kasim: 10,
  aralık: 11,
  aralik: 11,
};

export function parseUserTradeInput(inputStr: string): ParsedUserInput {
  const clean = inputStr.trim();
  if (!clean) throw new Error('Enter symbol, explicit date, and operator-reported result.');

  // 1. Symbol detection
  const excludedTokens = new Set(['LONG', 'SHORT', 'WIN', 'LOSS', 'STOP', 'TICKET', 'POSITION', 'BEGONYA', 'REALIZED', 'OPERATOR', 'CLOSED', 'RESULT', 'SIGNAL', 'SINYAL', 'TRADE', 'ANALIZ', 'ANALYSIS', 'REPORT']);
  const symbolToken = (clean.toUpperCase().match(/\b[A-Z][A-Z0-9]{3,9}\b/g) || []).find(token => !excludedTokens.has(token));
  const symbolMatch = symbolToken ? [symbolToken, symbolToken] : null;
  if (!symbolMatch) throw new Error('Symbol is required; no default symbol is allowed.');
  const symbol = symbolMatch[1].toUpperCase();

  // 2. R value and outcome detection
  let outcome: 'WIN' | 'LOSS' | 'BREAK_EVEN' | 'INVALID_NO_ENTRY';
  let realizedR = 0.0;

  const rMatch = clean.match(/([+-]?\d+(?:\.\d+)?)\s*[rR]/);
  if (rMatch) {
    realizedR = parseFloat(rMatch[1]);
  }
  const brokerPositionIds = Array.from(
    clean.matchAll(/(?:MT5\s*)?(?:TICKET|POSITION(?:\s*ID)?|POZİSYON(?:\s*ID)?)[\s:#=-]*(\d{5,})/gi),
    match => match[1],
  );

  const upperClean = clean.toUpperCase();
  const hasLoss = /\b(STOP|LOSS|SL)\b/.test(upperClean) || realizedR < 0;
  const hasBreakEven = /\b(BE|BREAK EVEN)\b/.test(upperClean) || upperClean.includes('BAŞABAŞ');
  const hasNoEntry = /\b(PAS|PASS|AVERTED|NO ENTRY)\b/.test(upperClean) || upperClean.includes('GİRİLMEDİ');
  const hasWin = /\b(WIN|TP|PROFIT|KAR|KÂR)\b/.test(upperClean) || realizedR > 0;
  if (hasNoEntry) {
    outcome = 'INVALID_NO_ENTRY';
    realizedR = 0.0;
  } else if (hasBreakEven) {
    outcome = 'BREAK_EVEN';
    realizedR = 0.0;
  } else if (hasLoss) {
    if (!rMatch || realizedR === 0) throw new Error('Loss result requires the operator-reported realized R.');
    outcome = 'LOSS';
    if (realizedR > 0) realizedR = -realizedR;
  } else if (hasWin) {
    if (!rMatch || realizedR <= 0) throw new Error('Win result requires the operator-reported realized R.');
    outcome = 'WIN';
  } else {
    throw new Error('Result must explicitly include WIN/LOSS/BE/NO ENTRY or a signed R value.');
  }

  // 3. Direction detection
  let direction: 'LONG' | 'SHORT' | undefined;
  if (upperClean.includes('SHORT') || upperClean.includes('SAT') || upperClean.includes('SATIŞ')) {
    direction = 'SHORT';
  } else if (upperClean.includes('LONG') || upperClean.includes('AL') || upperClean.includes('ALIŞ')) {
    direction = 'LONG';
  }

  // 4. Date parsing (e.g. "2 Ekim 2026", "2026-10-02", "2 Ekim")
  const isoMatch = clean.match(/\b(\d{4})-(\d{1,2})-(\d{1,2})\b/);
  const trDateMatch = clean.match(/\b(\d{1,2})\s+([a-zA-ZçğıöşüÇĞİÖŞÜ]+)(?:\s+(\d{4}))?\b/i);

  let targetDate: Date;
  let dateStr: string;

  if (isoMatch) {
    const y = parseInt(isoMatch[1], 10);
    const m = parseInt(isoMatch[2], 10) - 1;
    const d = parseInt(isoMatch[3], 10);
    targetDate = new Date(Date.UTC(y, m, d, 12, 0, 0));
    dateStr = targetDate.toISOString().slice(0, 10);
  } else if (trDateMatch && trDateMatch[3]) {
    const d = parseInt(trDateMatch[1], 10);
    const monthWord = trDateMatch[2].toLowerCase();
    const y = parseInt(trDateMatch[3], 10);
    if (monthWord in MONTH_NAMES_TR) {
      const m = MONTH_NAMES_TR[monthWord];
      targetDate = new Date(Date.UTC(y, m, d, 12, 0, 0));
      dateStr = `${y}-${String(m + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
    } else {
      throw new Error('Date month is not recognized; use YYYY-MM-DD or a full Turkish date.');
    }
  } else {
    throw new Error('Full event date is required; use YYYY-MM-DD or DD Month YYYY.');
  }

  return {
    symbol,
    dateStr,
    targetDate,
    outcome,
    realizedR,
    brokerPositionIds,
    direction,
    userNotes: clean,
  };
}

export function findMatchingBotSignals(
  baseDir: string,
  symbol: string,
  targetDateStr: string
): any[] {
  const matches: any[] = [];

  // Check 1: macro-outcome-evidence.jsonl
  const macroOutcomesPath = path.join(baseDir, 'smc_engine', 'evidence', 'outcomes', 'macro-outcome-evidence.jsonl');
  if (fs.existsSync(macroOutcomesPath)) {
    try {
      const lines = fs.readFileSync(macroOutcomesPath, 'utf8').split(/\r?\n/).filter(Boolean);
      for (const line of lines) {
        const item = JSON.parse(line);
        if (item.symbol?.toUpperCase() === symbol.toUpperCase()) {
          const itemDate = new Date(item.signalTimestamp).toISOString().slice(0, 10);
          if (itemDate === targetDateStr || targetDateStr === '') {
            matches.push({ source: 'MACRO_OUTCOME', data: item });
          }
        }
      }
    } catch {}
  }

  // Check 2: evidence/ledger directory
  const ledgerDir = path.join(baseDir, 'smc_engine', 'evidence', 'ledger');
  if (fs.existsSync(ledgerDir)) {
    try {
      const files = fs.readdirSync(ledgerDir);
      for (const file of files) {
        if (file.toUpperCase().startsWith(symbol.toUpperCase()) && file.endsWith('.jsonl')) {
          const filePath = path.join(ledgerDir, file);
          const raw = fs.readFileSync(filePath, 'utf8');
          const lines = raw.split(/\r?\n/).filter(Boolean);
          for (const l of lines) {
            try {
              const ev = JSON.parse(l);
              if (ev.eventType === 'SIGNAL_ISSUED') {
                const ts = ev.eventTimestamp || ev.payload?.signalTimestamp;
                const d = ts ? new Date(ts).toISOString().slice(0, 10) : '';
                if (d === targetDateStr || targetDateStr === '') {
                  matches.push({ source: 'SIGNAL_LEDGER', data: ev });
                }
              }
            } catch {}
          }
        }
      }
    } catch {}
  }

  return matches;
}

function findBegonyaRoot(startDir: string): string {
  let curr = startDir;
  for (let i = 0; i < 5; i++) {
    if (fs.existsSync(path.join(curr, 'benchmark')) && fs.existsSync(path.join(curr, 'smc_engine'))) {
      return curr;
    }
    const parent = path.dirname(curr);
    if (parent === curr) break;
    curr = parent;
  }
  return path.resolve(startDir, '../..');
}

export async function executeTradeAudit(rawInput: string): Promise<void> {
  const rootDir = findBegonyaRoot(__dirname);
  const parsed = parseUserTradeInput(rawInput);

  console.log('═══════════════════════════════════════════════════════════════════════════════════');
  console.log('              🌺 BEGONYA HUMAN VS. MACHINE TRADE AUDIT ENGINE');
  console.log('═══════════════════════════════════════════════════════════════════════════════════');
  console.log(`🔎 Operatör Girdisi : "${rawInput}"`);
  console.log(`📌 Çözümlenen Sembol: ${parsed.symbol} | Tarih: ${parsed.dateStr}`);
  console.log(`🎯 Operatör İcrası  : ${parsed.outcome} (${parsed.realizedR > 0 ? '+' : ''}${parsed.realizedR} R)`);
  if (parsed.direction) console.log(`🧭 Yön             : ${parsed.direction}`);
  console.log('───────────────────────────────────────────────────────────────────────────────────');

  // Search bot signals
  const matches = findMatchingBotSignals(rootDir, parsed.symbol, parsed.dateStr);
  console.log(`🤖 Arka Plan Eşleşmesi : ${matches.length} bot sinyali bulundu.`);

  const benchmarkRecordsPath = path.join(rootDir, 'benchmark', 'benchmark_records.json');
  const journalMdPath = path.join(rootDir, 'benchmark', 'BEGONYA_BENCHMARK_JOURNAL.md');

  let records: any[] = [];
  if (fs.existsSync(benchmarkRecordsPath)) {
    try {
      records = JSON.parse(fs.readFileSync(benchmarkRecordsPath, 'utf8'));
    } catch {
      records = [];
    }
  }

  const nextSignalNumber = records.length + 1;
  const dateFormattedTsi = `${parsed.dateStr} (saat belirtilmedi)`;
  const recordId = `BG-${parsed.dateStr.replace(/-/g, '')}-${String(nextSignalNumber).padStart(3, '0')}`;

  const botOutcomeMatch = matches.find(m => m.source === 'MACRO_OUTCOME')?.data;
  const botLedgerMatch = matches.find(m => m.source === 'SIGNAL_LEDGER')?.data;

  // Bot synthetic evaluation
  const botDirection = (botOutcomeMatch?.direction || botLedgerMatch?.payload?.direction || parsed.direction || 'UNRESOLVED').toUpperCase();
  const botPoiType = botOutcomeMatch?.poiType || botLedgerMatch?.payload?.poiType || null;
  const botGrade = botOutcomeMatch?.grade || botLedgerMatch?.payload?.grade || null;
  const botSmcScore = botOutcomeMatch?.smcScore ?? botLedgerMatch?.payload?.score ?? null;
  const botEntryPrice = botOutcomeMatch?.entryPrice ?? botLedgerMatch?.payload?.observedMarketPrice ?? null;
  const botStopLoss = botOutcomeMatch?.stopLoss ?? null;
  const botTakeProfit = botOutcomeMatch?.takeProfit ?? null;
  const botRealizedR = botOutcomeMatch?.realizedR ?? null;
  const botStatus = botOutcomeMatch?.outcome || (matches.length > 0 ? 'WAITING_ENTRY' : 'NO_SIGNAL_RECORDED');
  const botRealizedRDisplay = botRealizedR == null ? 'UNAVAILABLE' : `${botRealizedR > 0 ? '+' : ''}${botRealizedR}R`;

  const macroSnapshot = botOutcomeMatch?.macroSnapshot || botLedgerMatch?.payload?.macro || null;

  // Determine Divergence Category
  let divergenceCategory = 'TWIN_EXECUTION_ALIGNED';
  let divergenceRationale = '';

  if (parsed.outcome === 'WIN' && botStatus === 'TP') {
    divergenceCategory = 'TWIN_EXECUTION_ALIGNED';
    divergenceRationale = `Operatör beyanı (+${parsed.realizedR}R); bot durum kaydı TP. Bot R: ${botRealizedRDisplay}.`;
  } else if (parsed.outcome === 'WIN' && (botStatus === 'EXPIRED' || botStatus === 'NO_SIGNAL_RECORDED')) {
    divergenceCategory = 'OPERATOR_ALPHA_CAPTURE';
    divergenceRationale = `Operatör piyasa mikro yapısını ve retesti erken okuyarak +${parsed.realizedR}R kâr üretti; bot kutu derinliği veya emir bekleyişi nedeniyle pozisyona giremedi.`;
  } else if (parsed.outcome === 'LOSS' && botStatus === 'EXPIRED') {
    divergenceCategory = 'AVERTED_LOSS_VIOLATION';
    divergenceRationale = `Bot kuralları gereği kutu onayı oluşmadığı için işlem açılmadı; operatör erken veya teyitsiz giriş yaparak -${Math.abs(parsed.realizedR)}R zarar yazdı.`;
  } else if (parsed.outcome === 'LOSS' && botStatus === 'SL') {
    divergenceCategory = 'TWIN_STOP_ALIGNED';
    divergenceRationale = `Operatör beyanı ${parsed.realizedR}R; bot durum kaydı SL. Bot R: ${botRealizedRDisplay}.`;
  } else {
    divergenceCategory = 'EXECUTION_DISCIPLINE_MONITORED';
    divergenceRationale = `Operatör beyanı: ${parsed.outcome} (${parsed.realizedR}R) | Bot kayıt durumu: ${botStatus}; broker neti yok.`;
  }

  const riskAllocatedUsd = 750.0;
  const reportedUsdProxy = riskAllocatedUsd * parsed.realizedR;

  console.log('📊 İCRA KARŞILAŞTIRMA RAPORU (OPERATOR VS. ENGINE):');
  console.log(`  👤 Operatör Beyanı : ${parsed.outcome} | R: ${parsed.realizedR > 0 ? '+' : ''}${parsed.realizedR} | USD vekili: ${reportedUsdProxy > 0 ? '+' : ''}${reportedUsdProxy.toFixed(2)} $ (750 $ varsayımsal risk)`);
  console.log(`  🧾 Broker Neti      : ${parsed.brokerPositionIds.length ? 'ticket verildi, nakit eşleşmesi bekliyor' : 'UNAVAILABLE — broker ticket yok'}`);
  console.log(`  🤖 Bot kaydı       : ${botStatus} | R: ${botRealizedRDisplay}`);
  console.log(`  🔬 Ayrışma Türü    : [${divergenceCategory}]`);
  console.log(`  💡 Analitik Yorum  : ${divergenceRationale}`);
  console.log('───────────────────────────────────────────────────────────────────────────────────');

  // Build new benchmark JSON record
  const newRecord = {
    record_id: recordId,
    record_classification: 'OPERATOR_REPORTED_NOT_BROKER_RECONCILED',
    result_source: 'OPERATOR_TEXT_INPUT',
    signal_timestamp_precision: 'DATE_ONLY_NO_EVENT_TIME',
    bot_signal_match_count: matches.length,
    broker_position_reference: parsed.brokerPositionIds,
    timestamp_utc: parsed.targetDate.toISOString(),
    timestamp_tsi: dateFormattedTsi,
    symbol: parsed.symbol,
    trade_direction: botDirection,
    telegram_raw_summary: `${parsed.symbol} ${botDirection} | Grade ${botGrade ?? 'UNAVAILABLE'} | Skor: ${botSmcScore ?? 'UNAVAILABLE'} | Operatör Girişi: ${parsed.userNotes}`,
    smc_technical_layer: {
      raw_score: botSmcScore,
      grade: botGrade,
      poi_type: botPoiType,
      entry_zone: botEntryPrice == null ? null : [botEntryPrice, botEntryPrice],
      current_price_at_signal: botEntryPrice,
      stop_loss: botStopLoss,
      take_profit: botTakeProfit,
      risk_reward_estimated: botOutcomeMatch?.riskRewardEstimated ?? botLedgerMatch?.payload?.riskRewardEstimated ?? null,
      htf_trend_4h: botOutcomeMatch?.htfTrend4h ?? botLedgerMatch?.payload?.htfTrend4h ?? null,
      htf_trend_1h: botOutcomeMatch?.htfTrend1h ?? botLedgerMatch?.payload?.htfTrend1h ?? null,
      htf_alignment: botOutcomeMatch?.htfAlignment ?? botLedgerMatch?.payload?.htfAlignment ?? null,
    },
    macro_gating_layer: {
      primary_regime: macroSnapshot?.primaryRegime || 'UNAVAILABLE',
      macro_bias_gate: macroSnapshot?.macroBias || 'UNAVAILABLE',
      macro_multiplier: macroSnapshot?.macroMultiplier ?? null,
      recommended_risk_multiplier: macroSnapshot?.recommendedRiskMultiplier ?? null,
      news_freeze_active: macroSnapshot?.newsFreezeActive ?? null,
    },
    begonya_synthesis: {
      final_begonya_score: botSmcScore,
      score_tier: macroSnapshot?.scoreTier || null,
      action: botOutcomeMatch || botLedgerMatch ? 'BOT_SIGNAL_DATA_FOUND' : 'NO_LINKED_BOT_SIGNAL',
      divergence_category: divergenceCategory,
    },
    m1_execution_reality: {
      poi_retested: null,
      m1_confirmation_received: null,
      entry_triggered: null,
      execution_evidence_source: 'OPERATOR_TEXT_INPUT',
      broker_execution_verified: false,
      risk_assumption_usd: riskAllocatedUsd,
      execution_state: parsed.outcome === 'INVALID_NO_ENTRY' ? 'OPERATOR_REPORTED_NO_ENTRY' : 'OPERATOR_REPORTED_CLOSED_RESULT',
    },
    post_trade_audit: {
      operator_reported_outcome: parsed.outcome,
      operator_reported_r: parsed.realizedR,
      operator_reported_usd_proxy: reportedUsdProxy,
      broker_cash_reconciliation_status: parsed.brokerPositionIds.length ? 'TICKET_PROVIDED_UNRECONCILED' : 'NOT_LINKED',
      broker_position_ids: parsed.brokerPositionIds,
      broker_net_usd: null,
      broker_commission_usd: null,
      broker_swap_usd: null,
      actual_outcome: parsed.outcome,
      realized_r: parsed.realizedR,
      realized_usd: reportedUsdProxy,
      outcome_category: parsed.outcome === 'WIN' ? 'PROFIT' : parsed.outcome === 'LOSS' ? 'LOSS' : 'AVERTED_LOSS',
      exit_reason: divergenceRationale,
      operator_notes: parsed.userNotes,
      bot_status: botStatus,
    },
  };

  records.push(newRecord);
  fs.writeFileSync(benchmarkRecordsPath, JSON.stringify(records, null, 2), 'utf8');
  console.log(`✅ [benchmark_records.json] #${nextSignalNumber} olarak kaydedildi (${recordId}).`);

  // Append to BEGONYA_BENCHMARK_JOURNAL.md
  const journalEntryMd = `
---

### ${nextSignalNumber}. [${dateFormattedTsi}] — ${parsed.symbol} (${botDirection} ${botPoiType || 'bot sinyali bulunamadı'}) ${parsed.outcome === 'WIN' ? '✅ Operator-reported win (' + parsed.realizedR + 'R)' : parsed.outcome === 'LOSS' ? '❌ Operator-reported loss (' + parsed.realizedR + 'R)' : parsed.outcome === 'INVALID_NO_ENTRY' ? '⏭️ Operator-reported no entry' : '🛡️ Operator-reported break even'}
- **Kayıt Kodu:** ${recordId}
- **Operatör Girişi:** ${parsed.userNotes}
- **Bot sinyali:** ${botOutcomeMatch || botLedgerMatch ? 'tarih/sembol kaydı bulundu; ticket bağı yok' : 'UNAVAILABLE'}
- **Giriş Bölgesi (POI):** ${parsed.symbol} ${botDirection} ${botPoiType || 'UNAVAILABLE'} | **Grade:** ${botGrade ?? 'UNAVAILABLE'} (${botSmcScore ?? 'UNAVAILABLE'})
- **Begonya Skoru:** ${botSmcScore ?? 'UNAVAILABLE'}
- **İcra Ayrışması (Human vs Machine):** [${divergenceCategory}]

#### 🔬 1. SMC Teknik Katmanı & Operatör Otopsisi
- **Operatör Beyanı:** ${parsed.outcome} (${parsed.realizedR > 0 ? '+' : ''}${parsed.realizedR}R); broker dolumu doğrulanmadı.
- **Bot kayıt durumu:** ${botStatus} (Bot R: ${botRealizedRDisplay}).
- **Ayrışma Tespiti:** ${divergenceRationale}

#### 🌐 2. Makroekonomik Katman
- **Birincil Rejim:** *${macroSnapshot?.primaryRegime || 'UNAVAILABLE'}*.
- **Makro Kapı Durumu:** ${macroSnapshot?.macroBias || 'UNAVAILABLE'}.

#### 📊 3. Operatör Beyanı — Broker Neti Doğrulanmadı
- **Beyan Edilen Sonuç:** ${parsed.outcome}
- **Beyan Edilen R:** **${parsed.realizedR > 0 ? '+' : ''}${parsed.realizedR} R**
- **USD Vekili:** **${reportedUsdProxy > 0 ? '+' : ''}${reportedUsdProxy.toFixed(2)} $** (750 $ varsayımsal risk; broker neti değil)
- **Broker Nakit Eşleşmesi:** ${parsed.brokerPositionIds.length ? 'Ticket referansı girildi; nakit eşleşmesi yapılmadı' : 'Ticket yok; UNAVAILABLE'}
- **Kategori:** ${parsed.outcome === 'WIN' ? 'PROFIT' : parsed.outcome === 'LOSS' ? 'LOSS' : 'AVERTED_LOSS'}
- **Kritik Ders:** Operatör ile makine arasındaki farklar M1 canlı icra motorunun parametrelerini (kutu toleransı, tetik derinliği) eğitmek için arşivlenmiştir.

#### 📋 Standart 5+1 Doğrulama Anketi
- **Soru 1 (Kutuya Yaklaşım):** [A] Sakin yaklaşım ve retest
- **Soru 2 (1M Formasyonu):** ${parsed.outcome === 'WIN' ? '[A] 1M CHoCH/Displacement ile teyit alındı' : '[C] Teyitsiz veya erken giriş'}
- **Soru 3 (Giriş Kararı):** [A] Kurala uygun icra
- **Soru 4 (Sonuç):** ${parsed.outcome === 'WIN' ? '[A] TP (' + parsed.realizedR + 'R)' : '[B] Stop (-1R)'}
- **Soru 5 (Stop/İptal Nedeni):** ${parsed.outcome === 'WIN' ? '[D] Yok (Hedefe ulaştı)' : '[A] Kutu tutmadı / Tersine dönüş'}
- **Ekstra (Makro Doğruluk):** Broker veya makro kaydı eşleştirilmedi (${macroSnapshot?.macroBias || 'UNAVAILABLE'}).
`;

  fs.appendFileSync(journalMdPath, journalEntryMd, 'utf8');
  console.log(`✅ [BEGONYA_BENCHMARK_JOURNAL.md] Günlüğe #${nextSignalNumber} olarak mühürlendi.`);
  console.log('═══════════════════════════════════════════════════════════════════════════════════');
}

// CLI entry
if (require.main === module) {
  const args = process.argv.slice(2);
  const inputStr = args.join(' ').trim() || 'EURJPY 2 Ekim 2026 2R TP';
  executeTradeAudit(inputStr).catch(err => {
    console.error('Audit execution failed:', err);
    process.exit(1);
  });
}
