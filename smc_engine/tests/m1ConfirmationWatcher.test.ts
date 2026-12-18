import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import {
  M1ConfirmationWatcher,
  M1WatcherConfig,
  M1WatcherDependencies,
  classifyHtfPdRouting,
  currencyExposures,
  isHourBlocked,
} from '../server/m1ConfirmationWatcher';
import { Candle } from '../src/types';

const MINUTE = 60_000;
// Wednesday 2026-11-18 12:00 UTC = 15:00 TSI (not blocked, outside rollover window)
const T0 = Date.UTC(2026, 10, 18, 12, 0, 0);

const config: M1WatcherConfig = {
  maxActiveWatches: 8,
  ttlHours: 12,
  minNetRR: 2,
  htfConflictRiskMultiplier: 0.5,
  blockedHoursTsi: [21, 6],
  maxSameCurrencyExposure: 2,
  exposureWindowHours: 8,
  newsAlertMinutes: 30,
};

function candle(i: number, o: number, h: number, l: number, c: number): Candle {
  return { timestamp: T0 + i * MINUTE, open: o, high: h, low: l, close: c };
}

// Long EURUSD: touch -> inside -> inside -> 1M sweep -> displacement with 1M FVG
const confirmationSequence: Candle[] = [
  candle(0, 1.1015, 1.1016, 1.1008, 1.1009),
  candle(1, 1.1009, 1.1012, 1.1006, 1.1007),
  candle(2, 1.1007, 1.1009, 1.1006, 1.1007),
  candle(3, 1.1006, 1.1007, 1.1002, 1.1006),
  candle(4, 1.1010, 1.1020, 1.1010, 1.1019),
];

function makeCandidate(overrides: { target?: number; id?: string; symbol?: string } = {}): any {
  return {
    dedupeKey: overrides.id ?? 'EURUSD-long-OB-1',
    uniqueKey: overrides.id ?? 'EURUSD-long-OB-1',
    symbol: overrides.symbol ?? 'EURUSD',
    tradeDirection: 'long',
    poiType: 'OB',
    poi: { low: 1.1000, high: 1.1010 },
    expectancyPlan: { tp2: { price: overrides.target ?? 1.1040 }, recommendedRiskPct: 0.5 },
    gradeResult: { grade: 'A', totalScore: 7 },
    currentPrice: 1.1020,
    pd4H: 'discount',
    pd1H: 'discount',
  };
}

function setup(candles: Candle[], extra: Partial<M1WatcherDependencies> = {}) {
  let clock = T0 - 30_000;
  const sent: string[] = [];
  const deps: M1WatcherDependencies = {
    fetch1m: async () => candles,
    send: async text => { sent.push(text); return true; },
    now: () => clock,
    macroAllowed: () => true,
    newsStatus: () => ({ frozen: false }),
    storePath: null,
    outcomeLogPath: null,
    ...extra,
  };
  const watcher = new M1ConfirmationWatcher(deps, config);
  return { watcher, sent, setClock: (ms: number) => { clock = ms; } };
}

describe('M1ConfirmationWatcher', () => {
  it('sends a 1M entry confirmation with the 15M plan target when net R:R >= 2', async () => {
    const { watcher, sent, setClock } = setup(confirmationSequence);
    expect(watcher.register(makeCandidate(), { mode: 'FOLLOW_UP' })).toBe(true);
    setClock(T0 + 5 * MINUTE + 1_000);
    await watcher.tick();

    const record = watcher.list()[0];
    expect(record.status).toBe('ENTRY_SENT');
    expect(record.entry?.entryPrice).toBeCloseTo(1.10095, 5);
    expect(record.entry?.stopLoss).toBeCloseTo(1.10005, 5);
    expect(record.entry?.targetPrice).toBeCloseTo(1.1040, 5);
    expect(record.entry?.netRR).toBeGreaterThanOrEqual(2);
    expect(sent).toHaveLength(1);
    expect(sent[0]).toContain('1M GİRİŞ ONAYI');
  });

  it('halves risk for HTF P/D conflict setups and stays silent when R:R is insufficient', async () => {
    const { watcher, sent, setClock } = setup(confirmationSequence);
    watcher.register(makeCandidate({ target: 1.1015 }), { mode: 'CONFIRMATION_ONLY', reason: 'test' });
    expect(watcher.list()[0].riskMultiplier).toBe(0.5);
    setClock(T0 + 5 * MINUTE + 1_000);
    await watcher.tick();

    expect(watcher.list()[0].status).toBe('CONFIRMED_BLOCKED');
    expect(watcher.list()[0].blockReason).toContain('net R:R');
    expect(sent).toHaveLength(0);
  });

  it('blocks a confirmed entry before high impact news and tells FOLLOW_UP users why', async () => {
    const { watcher, sent, setClock } = setup(confirmationSequence, {
      newsStatus: () => ({ frozen: false, upcoming: { id: 'cpi', name: 'US CPI', minutes: 20, impact: 'HIGH' } }),
    });
    watcher.register(makeCandidate(), { mode: 'FOLLOW_UP' });
    setClock(T0 + 5 * MINUTE + 1_000);
    await watcher.tick();

    expect(watcher.list()[0].status).toBe('CONFIRMED_BLOCKED');
    expect(sent.some(text => text.includes('GİRİŞ YOK') && text.includes('US CPI'))).toBe(true);
  });

  it('sends a cancel note when the zone is sliced through without confirmation', async () => {
    const slice = [
      candle(0, 1.1015, 1.1016, 1.1008, 1.1009),
      candle(1, 1.1009, 1.1010, 1.0990, 1.0992),
    ];
    const { watcher, sent, setClock } = setup(slice);
    watcher.register(makeCandidate(), { mode: 'FOLLOW_UP' });
    setClock(T0 + 3 * MINUTE);
    await watcher.tick();

    expect(watcher.list()[0].status).toBe('INVALIDATED');
    expect(sent[0]).toContain('KURULUM İPTAL');
  });

  it('enforces the same-currency exposure cap', async () => {
    const { watcher, setClock } = setup(confirmationSequence);
    watcher.register(makeCandidate({ id: 'a' }), { mode: 'FOLLOW_UP' });
    watcher.register(makeCandidate({ id: 'b' }), { mode: 'FOLLOW_UP' });
    watcher.register(makeCandidate({ id: 'c' }), { mode: 'FOLLOW_UP' });
    setClock(T0 + 5 * MINUTE + 1_000);
    await watcher.tick();

    const statuses = watcher.list().map(r => r.status);
    expect(statuses.filter(s => s === 'ENTRY_SENT')).toHaveLength(2);
    expect(watcher.list()[2].blockReason).toContain('korelasyon limiti');
  });
});

describe('routing and helpers', () => {
  it('routes setups with opposite 4H or 1H premium/discount to M1-only unless trend continuation or high-score 4H-aligned', () => {
    expect(classifyHtfPdRouting({ tradeDirection: 'long', pd4H: 'premium', pd1H: 'discount' } as any).requiresM1Confirmation).toBe(true);
    expect(classifyHtfPdRouting({ tradeDirection: 'short', pd4H: 'premium', pd1H: 'discount' } as any).requiresM1Confirmation).toBe(true);
    expect(classifyHtfPdRouting({ tradeDirection: 'long', pd4H: 'discount', pd1H: 'eq' } as any).requiresM1Confirmation).toBe(false);

    // Approved institutional trend continuation delivers 15M card with defensive riskMultiplier
    const trendCont = classifyHtfPdRouting({
      tradeDirection: 'short',
      pd4H: 'discount',
      pd1H: 'discount',
      allowTrendContinuationPD: true,
    } as any);
    expect(trendCont.requiresM1Confirmation).toBe(false);
    expect(trendCont.riskMultiplier).toBe(0.5);

    // High-conviction score >= 8 where 4H P/D is NOT opposite delivers 15M card with x0.75 risk
    const highScore = classifyHtfPdRouting({
      tradeDirection: 'short',
      pd4H: 'eq',
      pd1H: 'discount',
      gradeResult: { totalScore: 9 },
    } as any);
    expect(highScore.requiresM1Confirmation).toBe(false);
    expect(highScore.riskMultiplier).toBe(0.75);
  });

  it('maps currency exposures', () => {
    expect(currencyExposures('EURJPY', 'long')).toEqual({ EUR: 1, JPY: -1 });
    expect(currencyExposures('BTCUSD', 'short')).toEqual({ BTC: -1, USD: 1 });
    expect(currencyExposures('NAS100', 'long')).toEqual({ NAS100: 1 });
  });

  it('handles wrap-around blocked hours', () => {
    expect(isHourBlocked(22, [21, 6])).toBe(true);
    expect(isHourBlocked(3, [21, 6])).toBe(true);
    expect(isHourBlocked(15, [21, 6])).toBe(false);
    expect(isHourBlocked(15, null)).toBe(false);
  });
});

describe('symbol quarantine', () => {
  const original = process.env.SYMBOL_QUARANTINE_PATH;
  afterEach(() => {
    if (original === undefined) delete process.env.SYMBOL_QUARANTINE_PATH;
    else process.env.SYMBOL_QUARANTINE_PATH = original;
  });

  it('treats quarantined symbols as blacklisted', () => {
    const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'quar-')), 'q.json');
    fs.writeFileSync(file, JSON.stringify({ symbols: [{ symbol: 'APTUSD' }, 'eurgbp'] }));
    process.env.SYMBOL_QUARANTINE_PATH = file;
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const universe = require('../server/universe');
    expect(universe.isSymbolBlacklisted('APTUSD')).toBe(true);
    expect(universe.isSymbolBlacklisted('EURGBP')).toBe(true);
    expect(universe.isSymbolBlacklisted('EURUSD')).toBe(false);
    expect(universe.isSymbolBlacklisted('GBPCHF')).toBe(true);
  });
});
