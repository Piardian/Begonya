import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import {
  DEFAULT_USER_SHADOW_CONFIG,
  UserShadowSignalContext,
  UserShadowStateMachine,
} from '../src/userShadowExecutionEngine';
import { UserShadowPortfolioTracker } from '../server/userShadowPortfolioTracker';
import { NotificationCandidate } from '../server/pipeline';
import { Candle } from '../src/types';

function bar(ts: number, open: number, high: number, low: number, close: number): Candle {
  return { timestamp: ts, open, high, low, close };
}

describe('UserShadowStateMachine — User Discretionary 1M Dynamic Fib 0.50 & 3-Tier Profit Engine', () => {
  const T0 = 1_700_000_000_000;
  const M1 = 60_000;

  test('enforces SHADOW_PAPER_ONLY safeguard and $10,000 / 1% ($100) risk defaults', () => {
    expect(DEFAULT_USER_SHADOW_CONFIG.executionMode).toBe('SHADOW_PAPER_ONLY');
    expect(DEFAULT_USER_SHADOW_CONFIG.realBrokerExecutionAllowed).toBe(false);
    expect(DEFAULT_USER_SHADOW_CONFIG.initialCapitalUsd).toBe(10_000);
    expect(DEFAULT_USER_SHADOW_CONFIG.riskPerTradePct).toBe(1.0);
    expect(DEFAULT_USER_SHADOW_CONFIG.riskPerTradeUsd).toBe(100);
    expect(DEFAULT_USER_SHADOW_CONFIG.minTargetRR).toBe(2.0);
  });

  test('Box NOT breached: 1st 1M CHoCH + Displacement -> Dynamic Fib 0.50 expansion -> 0.50 EQ limit fill', () => {
    const ctx: UserShadowSignalContext = {
      signalId: 'short_inside_box_1',
      symbol: 'USDJPY',
      direction: 'short',
      poiType: 'OB',
      zoneLow: 196,
      zoneHigh: 200,
      targetLiquidityPrice: 110,
      pipSize: 1,
      stopBufferPips: 0,
      createdAtMs: T0,
    };

    const sm = new UserShadowStateMachine(ctx);
    expect(sm.getPhase()).toBe('ARMED_WAITING_TOUCH');

    // 1. Price touches zone [196, 200], forms internal low 196 then sweeps 200
    sm.processCandle(bar(T0 + 1 * M1, 195, 199, 195, 198));
    expect(sm.getPhase()).toBe('MONITORING_1M_CHOCH');

    sm.processCandle(bar(T0 + 2 * M1, 198, 198, 196, 197));
    sm.processCandle(bar(T0 + 3 * M1, 197, 200, 196, 198)); // Peak sweepExtreme = 200

    // 2. Strong bearish displacement closes below 195 down to 160 -> 1st CHoCH!
    // Fib Anchor = 200, Impulse Extreme = 160 -> Fib 0.50 = 180
    sm.processCandle(bar(T0 + 4 * M1, 198, 198, 160, 162));
    let snap = sm.getSnapshot();
    expect(snap.phase).toBe('FIB_50_LIMIT_ARMED');
    expect(snap.boxBreached15m).toBe(false);
    expect(snap.requiredChochCount).toBe(1);
    expect(snap.chochCount).toBe(1);
    expect(snap.fibAnchor).toBe(200);
    expect(snap.fibImpulseExtreme).toBe(160);
    expect(snap.fib50EntryPrice).toBe(180);
    expect(snap.currentProjectedRR).toBeCloseTo(3.5, 2); // (180 - 110) / (200 - 180) = 70 / 20 = 3.5

    // 3. Price continues down to 140 WITHOUT touching 180 -> Dynamic Fib expands!
    // New Fib Anchor = 200, Impulse Extreme = 140 -> New Fib 0.50 = 170
    sm.processCandle(bar(T0 + 5 * M1, 162, 164, 140, 142));
    snap = sm.getSnapshot();
    expect(snap.phase).toBe('FIB_50_LIMIT_ARMED');
    expect(snap.fibImpulseExtreme).toBe(140);
    expect(snap.fib50EntryPrice).toBe(170);
    expect(snap.currentProjectedRR).toBeCloseTo(2.0, 2); // (170 - 110) / (200 - 170) = 60 / 30 = 2.0

    // 4. Price pulls back up to touch 170 -> Limit Order fills at 170!
    sm.processCandle(bar(T0 + 6 * M1, 142, 171, 141, 168));
    snap = sm.getSnapshot();
    expect(snap.phase).toBe('OPEN');
    expect(snap.entryPrice).toBe(170);
    expect(snap.stopLoss).toBe(200);
    expect(snap.riskDistance).toBe(30);
    expect(snap.tp1Price).toBe(140); // 1.0R
    expect(snap.tp2Price).toBe(110); // Liquidity pool (2.0R)
    expect(snap.targetR).toBeCloseTo(2.0, 2);
  });

  test('15M box breached -> does NOT cancel; waits for 2nd 1M CHoCH + Displacement -> Fib 0.50 Limit fill', () => {
    const ctx: UserShadowSignalContext = {
      signalId: 'long_sweep_15m_breach',
      symbol: 'EURJPY',
      direction: 'long',
      poiType: 'OB',
      zoneLow: 100,
      zoneHigh: 104,
      targetLiquidityPrice: 200,
      pipSize: 1,
      stopBufferPips: 0,
      createdAtMs: T0,
    };

    const sm = new UserShadowStateMachine(ctx);

    // Closed 15M candle closes BELOW zoneLow (95 < 100) -> liquidity sweep mode, NO cancel!
    sm.notify15mCandle(bar(T0 + 15 * M1, 103, 104, 92, 95));
    expect(sm.getPhase()).toBe('MONITORING_1M_CHOCH');
    expect(sm.getSnapshot().boxBreached15m).toBe(true);
    expect(sm.getSnapshot().requiredChochCount).toBe(2);

    // 1M candles below zone: form internal structure -> sweep -> 1st CHoCH
    sm.processCandle(bar(T0 + 16 * M1, 95, 97, 94, 96));
    sm.processCandle(bar(T0 + 17 * M1, 96, 98, 95, 96));
    sm.processCandle(bar(T0 + 18 * M1, 96, 96, 90, 93)); // deeper sweep low = 90
    // 1st CHoCH breaking 98 with bullish displacement
    sm.processCandle(bar(T0 + 19 * M1, 93, 101, 93, 100));

    // Must STILL wait because 15M breached the box and only 1 CHoCH occurred!
    let snap = sm.getSnapshot();
    expect(snap.chochCount).toBe(1);
    expect(snap.phase).toBe('MONITORING_1M_CHOCH');

    // Pullback forms confirmed 3-bar swing high peak at 105 (bar 20 < bar 21 > bar 22)
    sm.processCandle(bar(T0 + 20 * M1, 100, 105, 99, 101));
    sm.processCandle(bar(T0 + 21 * M1, 101, 102, 97, 98)); // confirms bar 20 (105) as pivot high

    // 2nd CHoCH + Displacement breaking 105 up to 110!
    // Fib Anchor = 90 (deepest sweep), Impulse Extreme = 110 -> Fib 0.50 = 100!
    sm.processCandle(bar(T0 + 22 * M1, 98, 110, 98, 109));
    snap = sm.getSnapshot();
    expect(snap.chochCount).toBe(2);
    expect(snap.phase).toBe('FIB_50_LIMIT_ARMED');
    expect(snap.fibAnchor).toBe(90);
    expect(snap.fibImpulseExtreme).toBe(110);
    expect(snap.fib50EntryPrice).toBe(100);

    // Retest touches 100 -> Filled!
    sm.processCandle(bar(T0 + 23 * M1, 108, 108, 99, 103));
    snap = sm.getSnapshot();
    expect(snap.phase).toBe('OPEN');
    expect(snap.entryPrice).toBe(100);
    expect(snap.stopLoss).toBe(90);
  });

  test('cancels immediately as CANCELLED_RR_BELOW_2R when Fib expansion pushes 0.50 EQ below 1:2 R', () => {
    const ctx: UserShadowSignalContext = {
      signalId: 'short_cancel_rr_below_2r',
      symbol: 'BTCUSD',
      direction: 'short',
      poiType: 'OB',
      zoneLow: 196,
      zoneHigh: 200,
      targetLiquidityPrice: 110,
      pipSize: 1,
      stopBufferPips: 0,
      createdAtMs: T0,
    };

    const sm = new UserShadowStateMachine(ctx);
    sm.processCandle(bar(T0 + 1 * M1, 195, 199, 195, 198));
    sm.processCandle(bar(T0 + 2 * M1, 198, 198, 196, 197));
    sm.processCandle(bar(T0 + 3 * M1, 197, 200, 196, 198));
    sm.processCandle(bar(T0 + 4 * M1, 198, 198, 160, 162)); // Fib 0.50 = 180, RR = 3.5

    expect(sm.getPhase()).toBe('FIB_50_LIMIT_ARMED');

    // Runs straight to 130 without touching 180 -> new Fib 0.50 = (200 + 130)/2 = 165
    // Risk = 200 - 165 = 35, Reward = 165 - 110 = 55 -> RR = 55/35 = 1.57 < 2.0 -> CANCELLED!
    sm.processCandle(bar(T0 + 5 * M1, 162, 163, 130, 132));
    const snap = sm.getSnapshot();
    expect(snap.phase).toBe('CANCELLED_RR_BELOW_2R');
    expect(snap.outcome).toBe('CANCELLED_RR_BELOW_2R');
    expect(snap.currentProjectedRR).toBeCloseTo(1.57, 2);
  });

  test('3-Tier Profit Case A: 1.0R (%50 TP) + Break-Even Stop closes at +0.50 R (+$50.00)', () => {
    const ctx: UserShadowSignalContext = {
      signalId: 'trade_tp1_be',
      symbol: 'USDCHF',
      direction: 'short',
      poiType: 'OB',
      zoneLow: 196,
      zoneHigh: 200,
      targetLiquidityPrice: 110,
      pipSize: 1,
      stopBufferPips: 0,
      createdAtMs: T0,
    };

    const sm = new UserShadowStateMachine(ctx);
    sm.processCandle(bar(T0 + 1 * M1, 195, 199, 195, 198));
    sm.processCandle(bar(T0 + 2 * M1, 198, 198, 196, 197));
    sm.processCandle(bar(T0 + 3 * M1, 197, 200, 196, 198));
    sm.processCandle(bar(T0 + 4 * M1, 198, 198, 140, 142)); // Fib 0.50 = 170
    sm.processCandle(bar(T0 + 5 * M1, 142, 171, 141, 168)); // Fills at 170 (SL=200, TP1=140, TP2=110)

    expect(sm.getPhase()).toBe('OPEN');

    // Reach 1.0R (140) -> 50% TP1 taken & Stop moved to BE (170)
    sm.processCandle(bar(T0 + 6 * M1, 168, 168, 139, 141));
    let snap = sm.getSnapshot();
    expect(snap.tp1Taken).toBe(true);
    expect(snap.beArmed).toBe(true);
    expect(snap.phase).toBe('OPEN');

    // Reverse back up to entry BE (170) -> closes at +0.50 R (+$50.00)
    sm.processCandle(bar(T0 + 7 * M1, 141, 172, 141, 171));
    snap = sm.getSnapshot();
    expect(snap.phase).toBe('CLOSED');
    expect(snap.outcome).toBe('TP1_BE');
    expect(snap.realizedR).toBe(0.5);
    expect(snap.realizedPnlUsd).toBe(50);
  });

  test('3-Tier Profit Case B: 50% at 1R + 25% at Liquidity Pool (TP2) + 25% trailed by 1M Swing High/Low', () => {
    const ctx: UserShadowSignalContext = {
      signalId: 'trade_tp2_swing_trail',
      symbol: 'EURJPY',
      direction: 'short',
      poiType: 'OB',
      zoneLow: 196,
      zoneHigh: 200,
      targetLiquidityPrice: 110,
      pipSize: 1,
      stopBufferPips: 0,
      createdAtMs: T0,
    };

    const sm = new UserShadowStateMachine(ctx);
    sm.processCandle(bar(T0 + 1 * M1, 195, 199, 195, 198));
    sm.processCandle(bar(T0 + 2 * M1, 198, 198, 196, 197));
    sm.processCandle(bar(T0 + 3 * M1, 197, 200, 196, 198));
    sm.processCandle(bar(T0 + 4 * M1, 198, 198, 140, 142)); // Fib 0.50 = 170
    sm.processCandle(bar(T0 + 5 * M1, 142, 171, 141, 168)); // Filled at 170 (SL=200, TP1=140 [1R], TP2=110 [2R])

    // Hit TP1 (140)
    sm.processCandle(bar(T0 + 6 * M1, 168, 169, 138, 140));
    expect(sm.getSnapshot().tp1Taken).toBe(true);
    expect(sm.getSnapshot().beArmed).toBe(true);

    // Hit TP2 (110 = 2.0R) -> takes 25% & arms trailing stop for remaining 25%
    sm.processCandle(bar(T0 + 7 * M1, 140, 141, 108, 109));
    let snap = sm.getSnapshot();
    expect(snap.tp2Taken).toBe(true);
    expect(snap.trailingArmed).toBe(true);
    expect(snap.trailingStopPrice).toBe(140); // Floored at TP1 (140 = +1.0R)

    // Runner moves down and creates a confirmed 1M Swing High at 104:
    // Bar 8: 95..100, Bar 9: 98..104 (Swing High!), Bar 10: 85..102 (confirms bar 9 high = 104!)
    sm.processCandle(bar(T0 + 8 * M1, 109, 100, 94, 96));
    sm.processCandle(bar(T0 + 9 * M1, 96, 104, 95, 102));
    sm.processCandle(bar(T0 + 10 * M1, 102, 101, 84, 86));

    snap = sm.getSnapshot();
    expect(snap.phase).toBe('OPEN');
    expect(snap.trailingStopPrice).toBe(104); // Ratcheted to 104 (+2.20R)!

    // Price reverses back up through trailing stop 104 -> closes final 25%!
    // Realized R = 0.50 * 1.0R + 0.25 * 2.0R + 0.25 * ((170 - 104) / 30 = 2.20R)
    //            = 0.50 + 0.50 + 0.55 = +1.55 R (+$155.00)
    sm.processCandle(bar(T0 + 11 * M1, 86, 106, 86, 105));
    snap = sm.getSnapshot();
    expect(snap.phase).toBe('CLOSED');
    expect(snap.outcome).toBe('TP2_TRAILED');
    expect(snap.exitPrice).toBe(104);
    expect(snap.realizedR).toBe(1.55);
    expect(snap.realizedPnlUsd).toBe(155);
  });

  test('3-Tier Profit Case C: Initial Stop-Loss hit before 1R closes at -1.00 R (-$100.00)', () => {
    const ctx: UserShadowSignalContext = {
      signalId: 'trade_sl',
      symbol: 'EURUSD',
      direction: 'long',
      poiType: 'FVG',
      zoneLow: 100,
      zoneHigh: 104,
      targetLiquidityPrice: 200,
      pipSize: 1,
      stopBufferPips: 0,
      createdAtMs: T0,
    };

    const sm = new UserShadowStateMachine(ctx);
    sm.processCandle(bar(T0 + 1 * M1, 105, 105, 100, 102)); // touch
    sm.processCandle(bar(T0 + 2 * M1, 102, 103, 100, 101)); // sweep low = 100
    sm.processCandle(bar(T0 + 3 * M1, 101, 120, 101, 119)); // 1st CHoCH -> Fib 0.50 = 110
    sm.processCandle(bar(T0 + 4 * M1, 118, 118, 109, 112)); // Retest fills at 110 (SL = 100)
    expect(sm.getPhase()).toBe('OPEN');

    // Drops through stop loss 100 before reaching TP1 (120)
    sm.processCandle(bar(T0 + 5 * M1, 112, 113, 99, 100));
    const snap = sm.getSnapshot();
    expect(snap.phase).toBe('CLOSED');
    expect(snap.outcome).toBe('SL');
    expect(snap.realizedR).toBe(-1.0);
    expect(snap.realizedPnlUsd).toBe(-100);
  });
});

describe('UserShadowPortfolioTracker — Portfolio Accounting & Persistence', () => {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'begonya-user-shadow-'));
  const statePath = path.join(tempDir, 'portfolio.json');
  const ledgerPath = path.join(tempDir, 'ledger.jsonl');

  beforeEach(() => {
    UserShadowPortfolioTracker.resetInstance();
    for (const f of [statePath, ledgerPath]) {
      if (fs.existsSync(f)) fs.unlinkSync(f);
    }
  });

  afterAll(() => {
    UserShadowPortfolioTracker.resetInstance();
    if (fs.existsSync(tempDir)) {
      fs.rmSync(tempDir, { recursive: true, force: true });
    }
  });

  test('tracks $10,000 capital, 1% risk ($100/trade), and persists closed shadow trade PnL accurately', () => {
    const tracker = UserShadowPortfolioTracker.getInstance({ statePath, ledgerPath });
    const baseTs = 1_700_000_000_000;
    const M1 = 60_000;

    const candidate: NotificationCandidate = {
      symbol: 'GBPUSD',
      tradeDirection: 'long',
      poiType: 'OB',
      poi: {
        formedAtIndex: 10,
        low: 1.1000,
        high: 1.1020,
        relatedEvent: { breakTimestamp: baseTs - 900_000 },
      } as any,
      gradeResult: {
        grade: 'A',
        totalScore: 86,
        entryAllowed: true,
        breakdown: {} as any,
        blockReasons: [],
      },
      uniqueKey: 'gbpusd_shadow_test_1',
      signalId: 'gbpusd_shadow_test_1',
      currentPrice: 1.1030,
      marketDataTimestamp: baseTs,
      poiFormedTimestamp: baseTs - 1_800_000,
      bias4H: 'bullish',
      bias1H: 'bullish',
      poiTestCount: 0,
      pd4H: 'discount',
      pd1H: 'discount',
      liquidityMagnet: {
        type: 'EQH',
        priceLevel: 1.1100,
        pointsCount: 2,
        distancePips: 80,
        isActive: true,
        description: 'EQH at 1.1100',
      },
    };

    const initialReport = tracker.getPortfolioReport();
    expect(initialReport.accountConfig.initialCapitalUsd).toBe(10_000);
    expect(initialReport.accountConfig.riskPerTradePct).toBe(1.0);
    expect(initialReport.accountConfig.executionMode).toBe('SHADOW_PAPER_ONLY');
    expect(initialReport.accountConfig.realBrokerExecutionAllowed).toBe(false);

    const registered = tracker.registerCandidate(candidate, { observedAtMs: baseTs });
    expect(registered).toBe(true);

    // Duplicate registration ignored
    expect(tracker.registerCandidate(candidate, { observedAtMs: baseTs })).toBe(false);

    // Feed 1M bars simulating zone touch -> CHoCH -> Fib 0.50 fill -> TP1 + BE close
    // Zone [1.1000, 1.1020], target = 1.1100, buffer = 1.5 pips = 0.00015
    const nowClock = baseTs + 20 * M1;
    tracker.on1mCandles(
      'GBPUSD',
      [
        bar(baseTs + 1 * M1, 1.1025, 1.1026, 1.1015, 1.1018), // touch
        bar(baseTs + 2 * M1, 1.1018, 1.1020, 1.1005, 1.1010), // sweep low = 1.1005 (SL = 1.10035)
        bar(baseTs + 3 * M1, 1.1010, 1.1045, 1.1010, 1.1042), // CHoCH > 1.1026 -> Fib 0.50 = (1.1005 + 1.1045)/2 = 1.1025
        bar(baseTs + 4 * M1, 1.1042, 1.1043, 1.1024, 1.1030), // Fill at 1.1025 (Risk = 0.00215, TP1 = 1.10465)
        bar(baseTs + 5 * M1, 1.1030, 1.1050, 1.1029, 1.1048), // Hit TP1 (1.10465) -> 50% TP & BE armed
        bar(baseTs + 6 * M1, 1.1048, 1.1048, 1.1024, 1.1025), // Return to BE (1.1025) -> Closed TP1_BE (+0.50R / +$50)
      ],
      { nowMs: nowClock }
    );

    const report = tracker.getPortfolioReport();
    expect(report.summary.closedTrades).toBe(1);
    expect(report.summary.winsCount).toBe(1);
    expect(report.summary.winRatePct).toBe(100);
    expect(report.summary.netRealizedR).toBe(0.5);
    expect(report.summary.netRealizedPnlUsd).toBe(50);
    expect(report.summary.currentBalanceUsd).toBe(10_050);

    // Verify durable persistence across restart
    UserShadowPortfolioTracker.resetInstance();
    const reloaded = UserShadowPortfolioTracker.getInstance({ statePath, ledgerPath });
    const reloadedReport = reloaded.getPortfolioReport();
    expect(reloadedReport.summary.currentBalanceUsd).toBe(10_050);
    expect(reloadedReport.summary.netRealizedR).toBe(0.5);
    expect(fs.existsSync(ledgerPath)).toBe(true);
  });
});
