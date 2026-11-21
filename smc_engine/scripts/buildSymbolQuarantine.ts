/**
 * Builds config/symbol_quarantine.json from the shadow outcome ledger.
 *
 * Rule (conservative, documented in the output file):
 *   - at least MIN_RESOLVED resolved (TP/SL) shadow outcomes for the symbol, and
 *   - at least MIN_CONFIRMED of them with simulated 1M confirmation, and
 *   - expectancy of the 1M-confirmed subset at the fixed 2R shadow target <= MAX_CONFIRMED_E2R.
 *
 * Usage (from smc_engine):  npm run quarantine:refresh
 */
import * as fs from 'fs';
import * as path from 'path';

const ROOT = process.cwd();
const LEDGER = process.env.SHADOW_LEDGER_PATH
  ?? path.join(ROOT, 'evidence', 'research', 'shadow_completed_outcomes.jsonl');
const OUTPUT = process.env.SYMBOL_QUARANTINE_PATH ?? path.join(ROOT, 'config', 'symbol_quarantine.json');
const MIN_RESOLVED = Number(process.env.QUARANTINE_MIN_RESOLVED ?? 40);
const MIN_CONFIRMED = Number(process.env.QUARANTINE_MIN_CONFIRMED ?? 15);
const MAX_CONFIRMED_E2R = Number(process.env.QUARANTINE_MAX_CONFIRMED_E2R ?? -0.10);
const NEVER_QUARANTINE = new Set(
  (process.env.QUARANTINE_EXEMPT ?? '').split(',').map(s => s.trim().toUpperCase()).filter(Boolean)
);

interface Row {
  recordId?: string;
  symbol?: string;
  outcome?: string;
  confirmationHypothesis?: { simulated1MStatus?: string };
}

function main(): void {
  if (!fs.existsSync(LEDGER)) {
    console.error(`Shadow ledger not found: ${LEDGER}`);
    process.exit(1);
  }
  const unique = new Map<string, Row>();
  for (const line of fs.readFileSync(LEDGER, 'utf8').split(/\r?\n/)) {
    if (!line.trim()) continue;
    try {
      const row = JSON.parse(line) as Row;
      if (row.recordId) unique.set(row.recordId, row);
    } catch {
      // skip malformed lines
    }
  }

  const stats = new Map<string, { n: number; tp: number; nConf: number; tpConf: number }>();
  for (const row of unique.values()) {
    if (!row.symbol || (row.outcome !== 'TP' && row.outcome !== 'SL')) continue;
    const s = stats.get(row.symbol) ?? { n: 0, tp: 0, nConf: 0, tpConf: 0 };
    s.n += 1;
    if (row.outcome === 'TP') s.tp += 1;
    if (row.confirmationHypothesis?.simulated1MStatus === 'CONFIRMED_ENTERED') {
      s.nConf += 1;
      if (row.outcome === 'TP') s.tpConf += 1;
    }
    stats.set(row.symbol, s);
  }

  const e2r = (n: number, tp: number): number => (n === 0 ? NaN : (tp * 2 - (n - tp)) / n);
  const symbols = [...stats.entries()]
    .filter(([symbol, s]) => !NEVER_QUARANTINE.has(symbol.toUpperCase())
      && s.n >= MIN_RESOLVED && s.nConf >= MIN_CONFIRMED && e2r(s.nConf, s.tpConf) <= MAX_CONFIRMED_E2R)
    .map(([symbol, s]) => ({
      symbol,
      resolved: s.n,
      confirmed: s.nConf,
      confirmedExpectancy2R: Number(e2r(s.nConf, s.tpConf).toFixed(3)),
    }))
    .sort((a, b) => a.confirmedExpectancy2R - b.confirmedExpectancy2R);

  const payload = {
    generatedAt: new Date().toISOString(),
    source: path.relative(ROOT, LEDGER),
    rule: {
      minResolved: MIN_RESOLVED,
      minConfirmed: MIN_CONFIRMED,
      maxConfirmedExpectancy2R: MAX_CONFIRMED_E2R,
      note: 'Shadow simulation; descriptive evidence only. Re-run periodically; delete a symbol entry to release it.',
    },
    symbols,
  };
  fs.mkdirSync(path.dirname(OUTPUT), { recursive: true });
  fs.writeFileSync(OUTPUT, JSON.stringify(payload, null, 2) + '\n');
  console.log(`Wrote ${symbols.length} quarantined symbols to ${OUTPUT}: ${symbols.map(s => s.symbol).join(', ') || '-'}`);
}

main();
