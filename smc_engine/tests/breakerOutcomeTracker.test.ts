import * as fs from 'fs';
import * as path from 'path';
import { PaperOutcomeTracker, evaluate1mChOChBreakerEntry } from '../server/paperOutcomeTracker';
import { NotificationCandidate } from '../server/pipeline';
import { StoredCandle } from '../server/candleStore';

describe('PaperOutcomeTracker — 1M CHoCH and Breaker Block Entry Protocol', () => {
  const testDir = path.join(__dirname, 'tmp_breaker_tracker');
  const statePath = path.join(testDir, 'test-breaker-state.json');

  beforeEach(() => {
    if (fs.existsSync(testDir)) {
      fs.rmSync(testDir, { recursive: true, force: true });
    }
    fs.mkdirSync(testDir, { recursive: true });
  });

  afterAll(() => {
    if (fs.existsSync(testDir)) {
      fs.rmSync(testDir, { recursive: true, force: true });
    }
  });

  test('does not fill blindly on box touch; requires 1M CHoCH, retest, and BOS before instant market entry', () => {
    const now = 1700000000000;
    const signal: any = {
      signalId: 'test_eurusd_breaker_1',
      symbol: 'EURUSD',
      direction: 'long',
      signalTimestamp: now,
      zoneLow: 1.1000,
      zoneHigh: 1.1020,
      status: 'WAITING_ENTRY',
      maximumFavorableExcursion: 0,
      maximumAdverseExcursion: 0,
    };

    const current15mCandle: StoredCandle = {
      timestamp: now + 15 * 60 * 1000,
      open: 1.1025,
      high: 1.1030,
      low: 1.1005, // Touches [1.1000, 1.1020]
      close: 1.1015,
    };

    // 1. Initial 1M candle touches zone: no sweep or CHoCH yet -> WAITING_CHOH_OR_RETEST
    const candles1mEarly: StoredCandle[] = [
      { timestamp: now + 60_000, open: 1.1018, high: 1.1019, low: 1.1015, close: 1.1018 },
    ];
    const resEarly = evaluate1mChOChBreakerEntry(signal, current15mCandle, candles1mEarly);
    expect(resEarly.status).toBe('WAITING_CHOH_OR_RETEST');

    // 2. Form internal swing high (chochLevel = 1.1020) and swing low (1.1010)
    // 3. Sweep low: pierce prior low to 1.1002 with 80% wick rejection
    // 4. CHoCH displacement: close 1.1027 > 1.1020 (Breaker High = 1.1020, Impulse High = 1.1028)
    // 5. Retest candle pulls back to low 1.1019 <= breakerHigh (1.1020) -> retest achieved, but BOS not yet formed!
    const candles1mRetestOnly: StoredCandle[] = [
      { timestamp: now + 60_000, open: 1.1018, high: 1.1019, low: 1.1015, close: 1.1018 }, // Touch
      { timestamp: now + 120_000, open: 1.1018, high: 1.1020, low: 1.1010, close: 1.1014 }, // Breaker candle (H: 1.1020)
      { timestamp: now + 180_000, open: 1.1014, high: 1.1018, low: 1.1012, close: 1.1016 },
      { timestamp: now + 240_000, open: 1.1016, high: 1.1017, low: 1.1002, close: 1.1014 }, // Sweep Low (extreme = 1.1002)
      { timestamp: now + 300_000, open: 1.1014, high: 1.1028, low: 1.1013, close: 1.1027 }, // CHoCH break (> 1.1020, impulse high = 1.1028)
      { timestamp: now + 360_000, open: 1.1027, high: 1.1028, low: 1.1019, close: 1.1024 }, // Retest into Breaker High (1.1020)
    ];
    const resRetestOnly = evaluate1mChOChBreakerEntry(signal, current15mCandle, candles1mRetestOnly);
    expect(resRetestOnly.status).toBe('WAITING_CHOH_OR_RETEST'); // Waiting for BOS!

    // 6. BOS candle: price breaks above impulse high (1.1028) and closes at 1.1031!
    // Instant market entry triggers on BOS confirmation!
    const candles1mComplete: StoredCandle[] = [
      ...candles1mRetestOnly,
      { timestamp: now + 420_000, open: 1.1024, high: 1.1033, low: 1.1023, close: 1.1031 }, // BOS break (> 1.1028)
    ];

    const resComplete = evaluate1mChOChBreakerEntry(signal, current15mCandle, candles1mComplete);
    expect(resComplete.status).toBe('FILLED');
    expect(resComplete.entryPrice).toBe(1.1031); // Market order on BOS candle close
    expect(resComplete.stopLoss).toBeLessThan(1.1019); // Retest low (1.1019) - buffer
    expect(resComplete.entryTimestamp).toBe(now + 420_000);
    expect(resComplete.reason).toContain('BOS confirmed market entry');
  });

  test('successfully enters when retest occurs several hours later (delayed retest)', () => {
    const now = 1700000000000;
    const signal: any = {
      signalId: 'test_delayed_retest_1',
      symbol: 'EURUSD',
      direction: 'long',
      signalTimestamp: now,
      zoneLow: 1.1000,
      zoneHigh: 1.1020,
      status: 'WAITING_ENTRY',
      maximumFavorableExcursion: 0,
      maximumAdverseExcursion: 0,
    };

    const current15mCandle: StoredCandle = {
      timestamp: now + 4 * 3600 * 1000, // 4 hours later within the 72h window
      open: 1.1030,
      high: 1.1050,
      low: 1.1010,
      close: 1.1045,
    };

    const candles1mDelayed: StoredCandle[] = [
      { timestamp: now + 60_000, open: 1.1018, high: 1.1019, low: 1.1015, close: 1.1018 }, // Touch
      { timestamp: now + 120_000, open: 1.1018, high: 1.1020, low: 1.1010, close: 1.1014 }, // Breaker candle (H: 1.1020)
      { timestamp: now + 180_000, open: 1.1014, high: 1.1018, low: 1.1012, close: 1.1016 },
      { timestamp: now + 240_000, open: 1.1016, high: 1.1017, low: 1.1002, close: 1.1014 }, // Sweep Low (extreme = 1.1002)
      { timestamp: now + 300_000, open: 1.1014, high: 1.1028, low: 1.1013, close: 1.1027 }, // CHoCH break (> 1.1020)
      
      // Price keeps rallying for 2 hours without immediate retest, pushing high to 1.1045!
      { timestamp: now + 3600_000, open: 1.1028, high: 1.1040, low: 1.1027, close: 1.1038 },
      { timestamp: now + 7200_000, open: 1.1038, high: 1.1045, low: 1.1035, close: 1.1042 },

      // 3 hours later: Price finally retraces to retest Breaker / Fib (low 1.1018 <= breaker 1.1020)
      { timestamp: now + 10800_000, open: 1.1035, high: 1.1035, low: 1.1018, close: 1.1022 }, // Retest achieved! Retest Low = 1.1018

      // Price rallies back up and breaks the impulse high (1.1045) for BOS!
      { timestamp: now + 11400_000, open: 1.1030, high: 1.1050, low: 1.1028, close: 1.1048 }, // BOS (> 1.1045)
    ];

    const res = evaluate1mChOChBreakerEntry(signal, current15mCandle, candles1mDelayed);
    expect(res.status).toBe('FILLED');
    expect(res.entryPrice).toBe(1.1048); // Market order on BOS break
    expect(res.stopLoss).toBeLessThan(1.1018); // Retest low (1.1018) - buffer
    expect(res.entryTimestamp).toBe(now + 11400_000);
    expect(res.reason).toContain('BOS confirmed market entry');
  });

  test('verifies default entry expiry is 72 hours', () => {
    const tracker = new PaperOutcomeTracker({ statePath });
    const config = (tracker as any).config;
    expect(config.entryExpiryMs).toBe(72 * 60 * 60 * 1000);
  });
});
