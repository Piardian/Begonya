import { Candle } from './types';

export type UserShadowPhase =
  | 'ARMED_WAITING_TOUCH'
  | 'MONITORING_1M_CHOCH'
  | 'FIB_50_LIMIT_ARMED'
  | 'OPEN'
  | 'CLOSED'
  | 'CANCELLED_RR_BELOW_2R'
  | 'INVALIDATED'
  | 'EXPIRED';

export type UserShadowOutcome =
  | 'TP1_BE'
  | 'TP2_TRAILED'
  | 'SL'
  | 'CANCELLED_RR_BELOW_2R'
  | 'INVALIDATED'
  | 'EXPIRED';

export interface UserShadowConfig {
  readonly initialCapitalUsd: number;
  readonly riskPerTradePct: number;
  readonly riskPerTradeUsd: number;
  readonly minTargetRR: number;
  readonly tp1AtR: number;
  readonly tp1Ratio: number;
  readonly tp2Ratio: number;
  readonly trailingRatio: number;
  readonly executionMode: 'SHADOW_PAPER_ONLY';
  readonly realBrokerExecutionAllowed: false;
}

export const DEFAULT_USER_SHADOW_CONFIG: UserShadowConfig = Object.freeze({
  initialCapitalUsd: 10000,
  riskPerTradePct: 1.0,
  riskPerTradeUsd: 100,
  minTargetRR: 2.0,
  tp1AtR: 1.0,
  tp1Ratio: 0.50,
  tp2Ratio: 0.25,
  trailingRatio: 0.25,
  executionMode: 'SHADOW_PAPER_ONLY',
  realBrokerExecutionAllowed: false,
});

export interface UserShadowSignalContext {
  readonly signalId: string;
  readonly symbol: string;
  readonly direction: 'long' | 'short';
  readonly poiType: 'OB' | 'FVG';
  readonly zoneLow: number;
  readonly zoneHigh: number;
  readonly targetLiquidityPrice: number;
  readonly pipSize: number;
  readonly stopBufferPips?: number;
  readonly displacementBodyRatioMin?: number;
  readonly maxWaitTouchMs?: number;
  readonly createdAtMs?: number;
}

export interface UserShadowSnapshot {
  readonly signalId: string;
  readonly symbol: string;
  readonly direction: 'long' | 'short';
  readonly poiType: 'OB' | 'FVG';
  readonly phase: UserShadowPhase;
  readonly outcome: UserShadowOutcome | null;
  readonly boxBreached15m: boolean;
  readonly requiredChochCount: 1 | 2;
  readonly chochCount: number;
  readonly sweepExtreme: number | null;
  readonly fibAnchor: number | null;
  readonly fibImpulseExtreme: number | null;
  readonly fib50EntryPrice: number | null;
  readonly stopLoss: number | null;
  readonly targetLiquidityPrice: number;
  readonly currentProjectedRR: number | null;
  readonly entryPrice: number | null;
  readonly entryTimestamp: number | null;
  readonly riskDistance: number | null;
  readonly tp1Price: number | null;
  readonly tp2Price: number | null;
  readonly targetR: number | null;
  readonly tp1Taken: boolean;
  readonly beArmed: boolean;
  readonly tp2Taken: boolean;
  readonly trailingArmed: boolean;
  readonly trailingStopPrice: number | null;
  readonly lastSwingLowAfterEntry: number | null;
  readonly lastSwingHighAfterEntry: number | null;
  readonly realizedR: number;
  readonly realizedPnlUsd: number;
  readonly exitPrice: number | null;
  readonly exitTimestamp: number | null;
  readonly terminationReason: string | null;
  readonly config: UserShadowConfig;
}

interface PendingDisplacementBreak {
  readonly chochLevel: number;
  readonly breakBarIndex: number;
}

/**
 * Autonomous Background Shadow Paper Trading Engine modeling the user's exact methodology:
 * 1. Wait in ambush for 15M POI zone touch (no blind limit order).
 * 2. If 15M stays inside the box -> require 1st 1M CHoCH + Displacement.
 *    If 15M closes beyond the box -> do NOT cancel; enter Sweep mode and require 2nd 1M CHoCH + Displacement.
 * 3. Pull Fibonacci from sweep extreme to displacement extreme and rest Limit Order at 0.50 (EQ).
 * 4. Dynamically expand Fibonacci while 0.50 EQ is untouched; cancel immediately if projected R:R to target drops < 1:2 R.
 * 5. Once filled at 0.50 EQ:
 *    - Tier 1 (1.0R): Take 50% TP, move Stop-Loss to Break-Even.
 *    - Tier 2 (Target Liquidity Pool): Take 25% TP, arm Swing High/Low trailing stop for remaining 25%.
 *    - Tier 3 (Final 25%): Trail behind confirmed 1M Swing Highs (Short) / Swing Lows (Long).
 */
export class UserShadowStateMachine {
  private readonly context: UserShadowSignalContext;
  private readonly config: UserShadowConfig;
  private readonly candles1m: Candle[] = [];
  private readonly stopBuffer: number;
  private readonly minBodyRatio: number;

  private phase: UserShadowPhase = 'ARMED_WAITING_TOUCH';
  private outcome: UserShadowOutcome | null = null;

  private boxBreached15m = false;
  private chochCount = 0;
  private monitorStartIndex = -1;
  private segmentStartIndex = 0;
  private lastChochIndex = -1;
  private sweepExtreme: number | null = null;
  private sweepExtremeIndex = -1;
  private pendingDisplacement: PendingDisplacementBreak | null = null;

  private fibAnchor: number | null = null;
  private fibImpulseExtreme: number | null = null;
  private fib50EntryPrice: number | null = null;
  private stopLoss: number | null = null;
  private currentProjectedRR: number | null = null;

  private entryPrice: number | null = null;
  private entryTimestamp: number | null = null;
  private entryCandleIndex = -1;
  private riskDistance: number | null = null;
  private tp1Price: number | null = null;
  private tp2Price: number | null = null;
  private targetR: number | null = null;

  private tp1Taken = false;
  private beArmed = false;
  private tp2Taken = false;
  private trailingArmed = false;
  private trailingStopPrice: number | null = null;

  private lastSwingLowAfterEntry: number | null = null;
  private lastSwingHighAfterEntry: number | null = null;

  private realizedR = 0;
  private realizedPnlUsd = 0;
  private exitPrice: number | null = null;
  private exitTimestamp: number | null = null;
  private terminationReason: string | null = null;

  constructor(context: UserShadowSignalContext, config: UserShadowConfig = DEFAULT_USER_SHADOW_CONFIG) {
    this.context = context;
    this.config = Object.freeze({
      ...config,
      executionMode: 'SHADOW_PAPER_ONLY',
      realBrokerExecutionAllowed: false,
    });
    const bufferPips = context.stopBufferPips ?? 1.5;
    this.stopBuffer = bufferPips * context.pipSize;
    this.minBodyRatio = context.displacementBodyRatioMin ?? 0.45;
  }

  public isTerminal(): boolean {
    return (
      this.phase === 'CLOSED' ||
      this.phase === 'CANCELLED_RR_BELOW_2R' ||
      this.phase === 'INVALIDATED' ||
      this.phase === 'EXPIRED'
    );
  }

  public getPhase(): UserShadowPhase {
    return this.phase;
  }

  public getSnapshot(): UserShadowSnapshot {
    return {
      signalId: this.context.signalId,
      symbol: this.context.symbol,
      direction: this.context.direction,
      poiType: this.context.poiType,
      phase: this.phase,
      outcome: this.outcome,
      boxBreached15m: this.boxBreached15m,
      requiredChochCount: this.boxBreached15m ? 2 : 1,
      chochCount: this.chochCount,
      sweepExtreme: this.sweepExtreme,
      fibAnchor: this.fibAnchor,
      fibImpulseExtreme: this.fibImpulseExtreme,
      fib50EntryPrice: this.fib50EntryPrice,
      stopLoss: this.stopLoss,
      targetLiquidityPrice: this.context.targetLiquidityPrice,
      currentProjectedRR: this.currentProjectedRR,
      entryPrice: this.entryPrice,
      entryTimestamp: this.entryTimestamp,
      riskDistance: this.riskDistance,
      tp1Price: this.tp1Price,
      tp2Price: this.tp2Price,
      targetR: this.targetR,
      tp1Taken: this.tp1Taken,
      beArmed: this.beArmed,
      tp2Taken: this.tp2Taken,
      trailingArmed: this.trailingArmed,
      trailingStopPrice: this.trailingStopPrice,
      lastSwingLowAfterEntry: this.lastSwingLowAfterEntry,
      lastSwingHighAfterEntry: this.lastSwingHighAfterEntry,
      realizedR: this.realizedR,
      realizedPnlUsd: this.realizedPnlUsd,
      exitPrice: this.exitPrice,
      exitTimestamp: this.exitTimestamp,
      terminationReason: this.terminationReason,
      config: this.config,
    };
  }

  /**
   * Processes a closed 15M candle while in ambush / setup monitoring phases.
   * Crucially: if the 15M candle closes beyond the box, this does NOT cancel!
   * Instead it marks `boxBreached15m = true`, requiring 2nd 1M CHoCH + Displacement.
   */
  public notify15mCandle(candle15m: Candle): UserShadowPhase {
    if (this.isTerminal() || this.phase === 'OPEN') {
      return this.phase;
    }

    const isLong = this.context.direction === 'long';
    const touched =
      candle15m.low <= this.context.zoneHigh && candle15m.high >= this.context.zoneLow;
    const breached = isLong
      ? candle15m.close < this.context.zoneLow
      : candle15m.close > this.context.zoneHigh;

    if (this.phase === 'ARMED_WAITING_TOUCH') {
      const waitWindowMs = this.context.maxWaitTouchMs ?? 72 * 3_600_000;
      const startMs = this.context.createdAtMs ?? candle15m.timestamp;
      if (candle15m.timestamp - startMs >= waitWindowMs) {
        this.terminate('EXPIRED', 'EXPIRED', candle15m.timestamp, null, '15M POI bekleme süresi (TTL) doldu; fiyat kutuya gelmedi.');
        return this.phase;
      }

      if (touched || breached) {
        this.phase = 'MONITORING_1M_CHOCH';
        this.monitorStartIndex = Math.max(0, this.candles1m.length);
        this.segmentStartIndex = this.monitorStartIndex;
        if (breached) {
          this.boxBreached15m = true;
        }
        // Only initialize sweepExtreme from 15M if no 1M data has established it yet
        if (this.sweepExtreme === null) {
          this.sweepExtreme = isLong ? candle15m.low : candle15m.high;
        } else {
          this.sweepExtreme = isLong
            ? Math.min(this.sweepExtreme, candle15m.low)
            : Math.max(this.sweepExtreme, candle15m.high);
        }
      }
      return this.phase;
    }

    if (breached && !this.boxBreached15m) {
      this.boxBreached15m = true;
      this.sweepExtreme = this.sweepExtreme === null
        ? (isLong ? candle15m.low : candle15m.high)
        : (isLong ? Math.min(this.sweepExtreme, candle15m.low) : Math.max(this.sweepExtreme, candle15m.high));

      // If 1st CHoCH already armed Fib 0.50 before the 15M close breached the box (and still unfilled),
      // transition back to MONITORING_1M_CHOCH so the 2nd CHoCH confirmation is required.
      if (this.phase === 'FIB_50_LIMIT_ARMED' && this.chochCount < 2) {
        this.phase = 'MONITORING_1M_CHOCH';
        this.fibAnchor = null;
        this.fibImpulseExtreme = null;
        this.fib50EntryPrice = null;
        this.stopLoss = null;
        this.currentProjectedRR = null;
        this.segmentStartIndex = Math.max(this.segmentStartIndex, this.lastChochIndex + 1);
      }
    }

    return this.phase;
  }

  /**
   * Processes an incoming closed 1M candle sequentially without lookahead.
   */
  public processCandle(candle: Candle): UserShadowPhase {
    this.candles1m.push(candle);
    const cIdx = this.candles1m.length - 1;

    if (this.isTerminal()) {
      return this.phase;
    }

    const isLong = this.context.direction === 'long';

    // 1. Phase: ARMED_WAITING_TOUCH
    if (this.phase === 'ARMED_WAITING_TOUCH') {
      const waitWindowMs = this.context.maxWaitTouchMs ?? 72 * 3_600_000;
      const startMs = this.context.createdAtMs ?? this.candles1m[0].timestamp;
      if (candle.timestamp - startMs >= waitWindowMs) {
        this.terminate('EXPIRED', 'EXPIRED', candle.timestamp, null, '72 saat içinde 15M POI kutusuna temas gerçekleşmedi.');
        return this.phase;
      }

      const touched =
        candle.low <= this.context.zoneHigh && candle.high >= this.context.zoneLow;
      const sweptBeyond = isLong
        ? candle.low <= this.context.zoneLow
        : candle.high >= this.context.zoneHigh;

      if (touched || sweptBeyond) {
        this.phase = 'MONITORING_1M_CHOCH';
        this.monitorStartIndex = cIdx;
        this.segmentStartIndex = cIdx;
        this.sweepExtreme = isLong ? candle.low : candle.high;
        this.sweepExtremeIndex = cIdx;
      }
      return this.phase;
    }

    // 2. Phase: MONITORING_1M_CHOCH
    if (this.phase === 'MONITORING_1M_CHOCH') {
      return this.handleMonitoringChoch(candle, cIdx);
    }

    // 3. Phase: FIB_50_LIMIT_ARMED
    if (this.phase === 'FIB_50_LIMIT_ARMED') {
      return this.handleFib50LimitArmed(candle, cIdx);
    }

    // 4. Phase: OPEN (3-Tier Profit & Swing Trailing Stop Management)
    if (this.phase === 'OPEN') {
      return this.handleOpenPosition(candle, cIdx, isLong);
    }

    return this.phase;
  }

  private handleMonitoringChoch(candle: Candle, cIdx: number): UserShadowPhase {
    const isLong = this.context.direction === 'long';
    const requiredCount: 1 | 2 = this.boxBreached15m ? 2 : 1;

    // Update deepest sweep extreme observed in monitoring
    if (this.sweepExtreme === null) {
      this.sweepExtreme = isLong ? candle.low : candle.high;
      this.sweepExtremeIndex = cIdx;
    } else if (isLong ? candle.low < this.sweepExtreme : candle.high > this.sweepExtreme) {
      this.sweepExtreme = isLong ? candle.low : candle.high;
      this.sweepExtremeIndex = cIdx;
      // Deeper sweep invalidates any weak unconfirmed displacement break
      this.pendingDisplacement = null;
    }

    // Check if an earlier CHoCH break without full single-bar displacement just got displacement follow-through
    if (this.pendingDisplacement !== null) {
      if (this.isDisplacementCandle(candle, isLong)) {
        const progressed = isLong
          ? candle.close > this.pendingDisplacement.chochLevel
          : candle.close < this.pendingDisplacement.chochLevel;
        if (progressed) {
          this.pendingDisplacement = null;
          return this.registerChochConfirmed(candle, cIdx, requiredCount);
        }
      }
      this.pendingDisplacement = null;
    }

    // Determine active structural CHoCH level to break
    const activeChochLevel = this.resolveActiveChochLevel(cIdx);
    if (activeChochLevel === null) {
      return this.phase;
    }

    const brokeLevel = isLong
      ? candle.close > activeChochLevel
      : candle.close < activeChochLevel;

    if (!brokeLevel) {
      return this.phase;
    }

    if (this.isDisplacementCandle(candle, isLong)) {
      return this.registerChochConfirmed(candle, cIdx, requiredCount);
    }

    // Allow 1-bar follow-through displacement confirmation
    this.pendingDisplacement = {
      chochLevel: activeChochLevel,
      breakBarIndex: cIdx,
    };
    return this.phase;
  }

  private resolveActiveChochLevel(cIdx: number): number | null {
    const isLong = this.context.direction === 'long';
    const searchFrom = this.segmentStartIndex;

    // Need at least 1 bar prior to current bar to have an internal level
    if (cIdx <= searchFrom) {
      return null;
    }

    // For 2nd CHoCH after 1st CHoCH already fired, require a genuine pullback / 3-bar pivot
    // formed strictly at/after `lastChochIndex` (or after a deeper sweep).
    const mustUseConfirmedPivot = this.chochCount >= 1;

    // Scan backwards from cIdx - 1 down to max(searchFrom, 1) for a confirmed 3-bar structural pivot
    // A 3-bar pivot high at p requires p - 1 and p + 1 both <= cIdx - 1?
    // Wait: at bar `cIdx`, bar `p = cIdx - 1` can be confirmed by `cIdx` itself ONLY if `cIdx` didn't break it;
    // so any pivot with `p <= cIdx - 1` whose left neighbor `p - 1 >= searchFrom` (or `>= 0`) and right neighbor `p + 1 <= cIdx`
    // that formed the counter-side peak before this breakout is valid if `p + 1 <= cIdx - 1` (or `p = cIdx - 2`).
    for (let p = cIdx - 1; p >= Math.max(1, searchFrom); p--) {
      // Cannot use the breakout bar itself (`cIdx`) to confirm and immediately break on the same bar
      // unless p <= cIdx - 1 and p + 1 <= cIdx - 1, EXCEPT when price broke the immediately prior candle high
      // after at least 1 pullback bar. Checking p + 1 <= cIdx - 1 ensures strict zero-lookahead swing confirmation
      // prior to bar cIdx!
      if (p + 1 > cIdx - 1) continue;

      const prev = this.candles1m[p - 1];
      const curr = this.candles1m[p];
      const next = this.candles1m[p + 1];

      if (isLong) {
        if (curr.high > prev.high && curr.high >= next.high) {
          // When awaiting 2nd CHoCH, ensure pivot formed on/after 1st CHoCH leg
          if (!mustUseConfirmedPivot || p >= this.lastChochIndex) {
            return curr.high;
          }
        }
      } else {
        if (curr.low < prev.low && curr.low <= next.low) {
          if (!mustUseConfirmedPivot || p >= this.lastChochIndex) {
            return curr.low;
          }
        }
      }
    }

    if (mustUseConfirmedPivot) {
      return null;
    }

    // Fallback for 1st CHoCH in fast V-shape zone reversals (no full 3-bar pivot yet before sweep):
    // Take internal high/low from prior bars between segmentStartIndex and cIdx - 1.
    // Specifically look at bars strictly before sweepExtremeIndex if sweep happened inside the segment,
    // otherwise all bars from segmentStartIndex to cIdx - 1.
    const upperBound = this.sweepExtremeIndex > searchFrom ? this.sweepExtremeIndex : cIdx;
    const priorBars = this.candles1m.slice(searchFrom, upperBound);
    if (priorBars.length === 0) {
      return null;
    }

    return isLong
      ? Math.max(...priorBars.map(b => b.high))
      : Math.min(...priorBars.map(b => b.low));
  }

  private registerChochConfirmed(
    candle: Candle,
    cIdx: number,
    requiredCount: 1 | 2
  ): UserShadowPhase {
    const isLong = this.context.direction === 'long';
    this.chochCount += 1;
    this.lastChochIndex = cIdx;

    if (this.chochCount < requiredCount) {
      // 1st CHoCH confirmed in 15M Sweep mode: keep monitoring until 2nd CHoCH + Displacement
      this.segmentStartIndex = cIdx;
      return this.phase;
    }

    // Required CHoCH count reached! Anchor Fibonacci and arm 0.50 (EQ) Limit Order
    const anchor = this.sweepExtreme ?? (isLong ? candle.low : candle.high);
    this.fibAnchor = anchor;
    this.stopLoss = isLong ? anchor - this.stopBuffer : anchor + this.stopBuffer;

    // Impulse extreme from sweep leg through current CHoCH candle
    const legBars = this.candles1m.slice(Math.max(0, this.monitorStartIndex), cIdx + 1);
    this.fibImpulseExtreme = isLong
      ? Math.max(...legBars.map(b => b.high))
      : Math.min(...legBars.map(b => b.low));

    this.recomputeFib50AndCheckRR(candle.timestamp);
    if (this.isTerminal()) {
      return this.phase;
    }

    this.phase = 'FIB_50_LIMIT_ARMED';
    return this.phase;
  }

  private recomputeFib50AndCheckRR(timestamp: number): void {
    if (this.fibAnchor === null || this.fibImpulseExtreme === null || this.stopLoss === null) {
      return;
    }

    const isLong = this.context.direction === 'long';
    this.fib50EntryPrice = this.fibAnchor + 0.50 * (this.fibImpulseExtreme - this.fibAnchor);

    const risk = Math.abs(this.fib50EntryPrice - this.stopLoss);
    const reward = isLong
      ? this.context.targetLiquidityPrice - this.fib50EntryPrice
      : this.fib50EntryPrice - this.context.targetLiquidityPrice;

    if (risk <= 0 || reward <= 0) {
      this.currentProjectedRR = 0;
      this.terminate(
        'CANCELLED_RR_BELOW_2R',
        'CANCELLED_RR_BELOW_2R',
        timestamp,
        null,
        '0.50 (EQ) giriş noktası hedef likidite havuzunu geçti; geçersiz R:R nedeniyle iptal edildi.'
      );
      return;
    }

    const rr = reward / risk;
    this.currentProjectedRR = Math.round(rr * 100) / 100;

    if (rr < this.config.minTargetRR) {
      this.terminate(
        'CANCELLED_RR_BELOW_2R',
        'CANCELLED_RR_BELOW_2R',
        timestamp,
        null,
        `Fibonacci genişledikçe 0.50 (EQ) noktasının hedefe R:R oranı ${this.currentProjectedRR.toFixed(2)}R < 1:${this.config.minTargetRR}R sınırının altına düştü; kurulum iptal edildi.`
      );
    }
  }

  private handleFib50LimitArmed(candle: Candle, cIdx: number): UserShadowPhase {
    if (
      this.fibAnchor === null ||
      this.fibImpulseExtreme === null ||
      this.fib50EntryPrice === null ||
      this.stopLoss === null
    ) {
      return this.phase;
    }

    const isLong = this.context.direction === 'long';

    // 1. Gap invalidation before touching 0.50 limit (opened directly beyond stop/anchor)
    const gappedPastStop = isLong
      ? candle.open <= this.stopLoss
      : candle.open >= this.stopLoss;
    if (gappedPastStop) {
      if (this.boxBreached15m && this.chochCount < 2) {
        this.sweepExtreme = isLong ? candle.low : candle.high;
        this.phase = 'MONITORING_1M_CHOCH';
        return this.phase;
      }
      this.terminate(
        'INVALIDATED',
        'INVALIDATED',
        candle.timestamp,
        null,
        'Fiyat 0.50 limit emri doldurulmadan boşluk bırakarak stop seviyesini deldi.'
      );
      return this.phase;
    }

    // 2. Check Retest Fill at current 0.50 (EQ) Limit Price
    const limitTouched = isLong
      ? candle.low <= this.fib50EntryPrice
      : candle.high >= this.fib50EntryPrice;

    if (limitTouched) {
      const filledPrice = this.fib50EntryPrice;
      const risk = Math.abs(filledPrice - this.stopLoss);
      const reward = isLong
        ? this.context.targetLiquidityPrice - filledPrice
        : filledPrice - this.context.targetLiquidityPrice;

      if (risk <= 0 || reward / risk < this.config.minTargetRR - 1e-9) {
        this.terminate(
          'CANCELLED_RR_BELOW_2R',
          'CANCELLED_RR_BELOW_2R',
          candle.timestamp,
          null,
          'Limit emir dolum anında R:R < 1:2 R; kurulum iptal edildi.'
        );
        return this.phase;
      }

      this.entryPrice = filledPrice;
      this.entryTimestamp = candle.timestamp;
      this.entryCandleIndex = cIdx;
      this.riskDistance = risk;
      this.tp1Price = isLong ? filledPrice + risk * this.config.tp1AtR : filledPrice - risk * this.config.tp1AtR;
      this.tp2Price = this.context.targetLiquidityPrice;
      this.targetR = Math.round((reward / risk) * 1000) / 1000;
      this.phase = 'OPEN';

      // Conservative intra-bar stop check on the exact entry candle
      const stoppedOnEntry = isLong
        ? candle.low <= this.stopLoss
        : candle.high >= this.stopLoss;
      if (stoppedOnEntry) {
        this.closeTrade('SL', -1.0, this.stopLoss, candle.timestamp, '0.50 (EQ) giriş mumunda doğrudan stop tetiklendi (-1.00 R).');
      }
      return this.phase;
    }

    // 3. 0.50 (EQ) NOT touched -> Dynamically expand Fibonacci if price pushed further in trade direction
    const extended = isLong
      ? candle.high > this.fibImpulseExtreme
      : candle.low < this.fibImpulseExtreme;

    if (extended) {
      this.fibImpulseExtreme = isLong ? candle.high : candle.low;
      this.recomputeFib50AndCheckRR(candle.timestamp);
    }

    return this.phase;
  }

  private handleOpenPosition(candle: Candle, cIdx: number, isLong: boolean): UserShadowPhase {
    if (
      this.entryPrice === null ||
      this.stopLoss === null ||
      this.riskDistance === null ||
      this.tp1Price === null ||
      this.tp2Price === null ||
      this.targetR === null
    ) {
      return this.phase;
    }

    // --- Step A: Evaluate stops and TP tiers using state at START of bar (strictly no lookahead) ---

    // Tier 3 Active: Remaining 25% trailed by 1M Swing High/Low
    if (this.trailingArmed && this.trailingStopPrice !== null) {
      const hitTrailingStop = isLong
        ? candle.low <= this.trailingStopPrice
        : candle.high >= this.trailingStopPrice;

      if (hitTrailingStop) {
        const trailingExitPrice = this.trailingStopPrice;
        const trailingExitR =
          (isLong ? trailingExitPrice - this.entryPrice : this.entryPrice - trailingExitPrice) /
          this.riskDistance;

        const compositeR =
          this.config.tp1Ratio * this.config.tp1AtR +
          this.config.tp2Ratio * this.targetR +
          this.config.trailingRatio * trailingExitR;

        this.closeTrade(
          'TP2_TRAILED',
          compositeR,
          trailingExitPrice,
          candle.timestamp,
          `%50 TP1 (+1.0R) + %25 TP2 (+${this.targetR.toFixed(2)}R) + %25 1M Swing Trailing Stop (+${trailingExitR.toFixed(2)}R) kapandı.`
        );
        return this.phase;
      }
    } else if (this.tp1Taken && !this.tp2Taken) {
      // Tier 2: BE is armed at entryPrice for remaining 50%, waiting for Target Liquidity Pool (TP2)
      const hitBE = isLong
        ? candle.low <= this.entryPrice
        : candle.high >= this.entryPrice;
      const hitTP2 = isLong
        ? candle.high >= this.tp2Price
        : candle.low <= this.tp2Price;

      // Conservative worst-case if both BE and TP2 lie inside the same 1M bar
      if (hitBE) {
        const compositeR = this.config.tp1Ratio * this.config.tp1AtR; // 0.50 * 1.0 + 0.50 * 0 = +0.50R
        this.closeTrade(
          'TP1_BE',
          compositeR,
          this.entryPrice,
          candle.timestamp,
          '1.0R (%50 TP) sonrası fiyat BE seviyesine döndü; kalan %50 sıfır zararla kapandı (+0.50 R).'
        );
        return this.phase;
      }

      if (hitTP2) {
        this.tp2Taken = true;
        this.trailingArmed = true;
        const swingStop = isLong ? this.lastSwingLowAfterEntry : this.lastSwingHighAfterEntry;
        if (isLong) {
          this.trailingStopPrice = swingStop !== null ? Math.max(this.tp1Price, swingStop) : this.tp1Price;
        } else {
          this.trailingStopPrice = swingStop !== null ? Math.min(this.tp1Price, swingStop) : this.tp1Price;
        }
      }
    } else if (!this.tp1Taken) {
      // Tier 1: Waiting for 1.0R (TP1) vs initial Stop Loss
      const hitSL = isLong
        ? candle.low <= this.stopLoss
        : candle.high >= this.stopLoss;
      const hitTP1 = isLong
        ? candle.high >= this.tp1Price
        : candle.low <= this.tp1Price;

      // Conservative SL-first assumption
      if (hitSL) {
        this.closeTrade(
          'SL',
          -1.0,
          this.stopLoss,
          candle.timestamp,
          '1.0R hedefine ulaşmadan başlangıç Stop-Loss tetiklendi (-1.00 R).'
        );
        return this.phase;
      }

      if (hitTP1) {
        this.tp1Taken = true;
        this.beArmed = true;

        // Check if massive continuation candle ALSO hit TP2 without ever pulling back to BE
        const neverTouchedBE = isLong
          ? candle.open > this.entryPrice && candle.low > this.entryPrice
          : candle.open < this.entryPrice && candle.high < this.entryPrice;
        const hitTP2 = isLong
          ? candle.high >= this.tp2Price
          : candle.low <= this.tp2Price;

        if (neverTouchedBE && hitTP2) {
          this.tp2Taken = true;
          this.trailingArmed = true;
          const swingStop = isLong ? this.lastSwingLowAfterEntry : this.lastSwingHighAfterEntry;
          if (isLong) {
            this.trailingStopPrice = swingStop !== null ? Math.max(this.tp1Price, swingStop) : this.tp1Price;
          } else {
            this.trailingStopPrice = swingStop !== null ? Math.min(this.tp1Price, swingStop) : this.tp1Price;
          }
        }
      }
    }

    // --- Step B: Check 3-bar 1M fractal swing pivot confirmation at `pIdx = cIdx - 1` ---
    this.updatePostEntrySwingPivots(cIdx, isLong);

    return this.phase;
  }

  private updatePostEntrySwingPivots(cIdx: number, isLong: boolean): void {
    const pIdx = cIdx - 1;
    if (pIdx < 1 || pIdx - 1 < 0) return;

    const pivotBar = this.candles1m[pIdx];
    if (this.entryTimestamp === null || pivotBar.timestamp < this.entryTimestamp) {
      return;
    }

    const leftBar = this.candles1m[pIdx - 1];
    const rightBar = this.candles1m[cIdx];

    if (isLong) {
      // 3-bar 1M Swing Low: c[i-1].low < c[i-2].low && c[i-1].low <= c[i].low
      if (pivotBar.low < leftBar.low && pivotBar.low <= rightBar.low) {
        this.lastSwingLowAfterEntry =
          this.lastSwingLowAfterEntry === null
            ? pivotBar.low
            : Math.max(this.lastSwingLowAfterEntry, pivotBar.low);

        if (this.trailingArmed && this.trailingStopPrice !== null && this.tp1Price !== null) {
          const flooredSwing = Math.max(this.tp1Price, pivotBar.low);
          if (flooredSwing > this.trailingStopPrice) {
            this.trailingStopPrice = flooredSwing;
          }
        }
      }
    } else {
      // 3-bar 1M Swing High: c[i-1].high > c[i-2].high && c[i-1].high >= c[i].high
      if (pivotBar.high > leftBar.high && pivotBar.high >= rightBar.high) {
        this.lastSwingHighAfterEntry =
          this.lastSwingHighAfterEntry === null
            ? pivotBar.high
            : Math.min(this.lastSwingHighAfterEntry, pivotBar.high);

        if (this.trailingArmed && this.trailingStopPrice !== null && this.tp1Price !== null) {
          const ceilingSwing = Math.min(this.tp1Price, pivotBar.high);
          if (ceilingSwing < this.trailingStopPrice) {
            this.trailingStopPrice = ceilingSwing;
          }
        }
      }
    }
  }

  private isDisplacementCandle(c: Candle, isLong: boolean): boolean {
    const range = c.high - c.low;
    if (range <= 0) return false;
    const isDirectional = isLong ? c.close > c.open : c.close < c.open;
    if (!isDirectional) return false;
    const bodyRatio = Math.abs(c.close - c.open) / range;
    return bodyRatio >= this.minBodyRatio;
  }

  private closeTrade(
    outcome: UserShadowOutcome,
    rawRealizedR: number,
    exitPrice: number,
    timestamp: number,
    reason: string
  ): void {
    const roundedR = Math.round(rawRealizedR * 100) / 100;
    const pnlUsd = Math.round(roundedR * this.config.riskPerTradeUsd * 100) / 100;
    this.realizedR = roundedR;
    this.realizedPnlUsd = pnlUsd;
    this.terminate('CLOSED', outcome, timestamp, exitPrice, reason);
  }

  private terminate(
    phase: UserShadowPhase,
    outcome: UserShadowOutcome,
    timestamp: number,
    exitPrice: number | null,
    reason: string
  ): void {
    this.phase = phase;
    this.outcome = outcome;
    this.exitTimestamp = timestamp;
    this.exitPrice = exitPrice;
    this.terminationReason = reason;
  }
}
