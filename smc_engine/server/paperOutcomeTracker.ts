import * as fs from 'fs';
import * as path from 'path';
import { atomicWriteFileSync } from './atomicFile';
import { JsonlEvidenceStore, EvidenceStore } from './evidenceStore';
import type { NotificationCandidate } from './pipeline';
import { CandleStore, StoredCandle } from './candleStore';
import type { OrderBlock, FVG } from '../src/types';
import type { FeasibleEntryRange } from '../src/tradeExpectancyEngine';
import { recordSignalFlowEvent } from './signalFlowMeasurement';
import { detectAssetClass, getPipSize } from '../src/assetMetrics';
import { selectPaperTarget } from '../src/paperOutcomeTracker';
import { FileSignalLedger } from './signalLedger';
import {
  captureMacroSnapshot,
  createFallbackMacroSnapshot,
  FileMacroOutcomeStore,
  MacroOutcomeEvidenceRecord,
  MacroOutcomeStore,
  MacroSnapshot,
  estimateDynamicTransactionCost,
  ForecastHorizonType,
  MacroGatingCohortType,
  classifyPlannedHorizon,
} from './macroOutcomeEvidence';

export type PaperOutcomeType = 'TP' | 'SL' | 'BE' | 'EXPIRED' | 'CANCELLED' | 'UNKNOWN';
type Direction = NotificationCandidate['tradeDirection'];

export interface TrackedSignal {
  signalId: string;
  symbol: string;
  direction: Direction;
  signalTimestamp: number;
  poiType?: 'OB' | 'FVG';
  grade?: string;
  smcScore?: number;
  macroSnapshot?: MacroSnapshot;
  liquidityMagnet?: NotificationCandidate['liquidityMagnet'];
  opposingObstacle?: NotificationCandidate['opposingObstacle'];
  zoneLow: number;
  zoneHigh: number;
  entryPrice: number | null;
  stopLoss: number | null;
  takeProfit: number | null;
  riskDistance: number | null;
  targetR?: number;
  entryTriggeredAt: number | null;
  lastProcessedCandleTimestamp: number;
  beArmed: boolean;
  partialTpTaken?: boolean;
  tp2Taken?: boolean;
  trailingArmed?: boolean;
  trailingStopR?: number;
  maximumFavorableExcursion: number;
  maximumAdverseExcursion: number;
  status: 'WAITING_ENTRY' | 'OPEN' | 'CLOSED';
  outcome?: PaperOutcomeType;
  exitTimestamp?: number;
  exitReason?: string;

  // Measurement & Provenance extensions
  exAnteForecastHorizon: ForecastHorizonType;
  macroGatingCohort: MacroGatingCohortType;
  macroDecisionAtSignal: 'PROCEED' | 'WAIT' | 'BLOCK';
  isShadowCounterfactual: boolean;
  ambiguousIntracandleConflict: boolean;
  signalGeneratedAt: string;
  signalAvailableAtMs?: number;
  candleClosedAt?: string;
  plannedHoldingTimeMs?: number;
  executionPolicyId?: string;
  partialTpEnabled?: boolean;
  executionConfig?: PaperOutcomeTrackerConfig;
  plannedStopLoss?: number;
  plannedTakeProfit?: number;
  plannedEntryRange?: FeasibleEntryRange;
}

interface TrackerState {
  version: 1;
  signals: Record<string, TrackedSignal>;
}

export interface PaperOutcomeTrackerConfig {
  readonly entryExpiryMs: number;
  readonly maxHoldBars: number;
  readonly riskReward: number;
  readonly breakEvenAtR: number;
  readonly stopBufferPips: number;
  readonly partialTpAtR?: number;
  readonly partialTpRatio?: number;
  readonly enablePartialTp?: boolean;
  readonly enableTieredTrailing?: boolean;
  readonly tp2AtR?: number;
  readonly tp2Ratio?: number;
  readonly trailingRatio?: number;
}

const DEFAULT_CONFIG: PaperOutcomeTrackerConfig = Object.freeze({
  entryExpiryMs: 72 * 60 * 60 * 1000, // 72 Hours (3 Days) Entry Expiration Window
  maxHoldBars: 32,
  riskReward: 2,
  breakEvenAtR: 1.0, // 1.0R Move to Break-Even & Take 50% TP
  stopBufferPips: 2,
  partialTpAtR: 1.0, // 50% TP at 1.0R
  partialTpRatio: 0.5,
  enablePartialTp: true,
  enableTieredTrailing: true,
  tp2AtR: 2.0, // 25% TP at 2.0R & Arm Trailing Stop
  tp2Ratio: 0.25,
  trailingRatio: 0.25,
});

export function calculateAssetCalibratedStopBuffer(symbol: string, zoneLow: number, zoneHigh: number): number {
  const assetClass = detectAssetClass(symbol);
  const upper = symbol.toUpperCase();
  const zoneWidth = Math.abs(zoneHigh - zoneLow);

  switch (assetClass) {
    case 'FOREX':
      return 2.0 * 0.0001; // 2.0 pips
    case 'FOREX_JPY':
      return 2.5 * 0.01; // 2.5 pips
    case 'COMMODITY':
      if (upper.startsWith('XAU')) {
        return Math.max(1.50, zoneWidth * 0.10);
      }
      return Math.max(0.15, zoneWidth * 0.10);
    case 'INDEX':
      return Math.max(10.0, zoneWidth * 0.10);
    case 'CRYPTO':
      if (upper.startsWith('BTC')) {
        return Math.max(35.0, zoneWidth * 0.10);
      }
      if (upper.startsWith('ETH')) {
        return Math.max(3.50, zoneWidth * 0.10);
      }
      if (upper.startsWith('SOL')) {
        return Math.max(0.35, zoneWidth * 0.10);
      }
      return Math.max(getPipSize(symbol) * 5, zoneWidth * 0.10);
    default:
      return 2.0 * getPipSize(symbol);
  }
}

export function isSliceThroughCandle(
  direction: 'long' | 'short',
  candle: StoredCandle,
  zoneLow: number,
  zoneHigh: number
): boolean {
  if (direction === 'long') {
    return candle.open > zoneLow && candle.close < zoneLow;
  } else {
    return candle.open < zoneHigh && candle.close > zoneHigh;
  }
}

export function evaluateEntryCandleReaction(
  direction: 'long' | 'short',
  candle: StoredCandle,
  zoneLow: number,
  zoneHigh: number
): boolean {
  const range = candle.high - candle.low;
  if (range <= 0) return true;

  if (direction === 'long') {
    const lowerWick = Math.min(candle.open, candle.close) - candle.low;
    const lowerWickRatio = lowerWick / range;
    const isBullClose = candle.close >= candle.open;
    // Adverse knife drop: closed bearish with less than 15% lower wick deep in zone
    if (!isBullClose && lowerWickRatio < 0.15 && candle.close <= zoneLow + (zoneHigh - zoneLow) * 0.4) {
      return false;
    }
    return true;
  } else {
    const upperWick = candle.high - Math.max(candle.open, candle.close);
    const upperWickRatio = upperWick / range;
    const isBearClose = candle.close <= candle.open;
    // Adverse spike: closed bullish with less than 15% upper wick deep in zone
    if (!isBearClose && upperWickRatio < 0.15 && candle.close >= zoneHigh - (zoneHigh - zoneLow) * 0.4) {
      return false;
    }
    return true;
  }
}

export function touchesZoneWithSpread(
  candle: StoredCandle,
  zoneLow: number,
  zoneHigh: number,
  direction: Direction,
  symbol: string
): boolean {
  const pip = getPipSize(symbol);
  // Spread buffer: Long entry needs Ask <= zoneHigh (Bid <= zoneHigh - spread)
  const spreadDist = pip * 1.0;
  if (direction === 'long') {
    return candle.low + spreadDist <= zoneHigh && candle.high >= zoneLow;
  } else {
    return candle.high - spreadDist >= zoneLow && candle.low <= zoneHigh;
  }
}

export interface BreakerEvaluationResult {
  readonly status: 'FILLED' | 'WAITING_CHOH_OR_RETEST' | 'CANCELLED';
  readonly entryPrice?: number;
  readonly stopLoss?: number;
  readonly entryTimestamp?: number;
  readonly reason?: string;
}

export function evaluate1mChochRetestBosEntry(
  signal: TrackedSignal,
  current15mCandle: StoredCandle,
  candles1m: readonly StoredCandle[]
): BreakerEvaluationResult {
  const isLong = signal.direction === 'long';
  const buffer = calculateAssetCalibratedStopBuffer(signal.symbol, signal.zoneLow, signal.zoneHigh);
  const invalidationLevel = isLong ? signal.zoneLow - buffer : signal.zoneHigh + buffer;

  const maxCandleTime = current15mCandle.timestamp + 15 * 60 * 1000;
  const window1m = candles1m
    .filter(c => c.timestamp >= (signal.signalAvailableAtMs ?? signal.signalTimestamp) && c.timestamp <= maxCandleTime)
    .sort((a, b) => a.timestamp - b.timestamp);

  if (window1m.length === 0) {
    return { status: 'WAITING_CHOH_OR_RETEST' };
  }

  // 1. Find the first 1M candle that enters/touches the 15M POI zone
  let touchIdx = -1;
  for (let i = 0; i < window1m.length; i++) {
    const c = window1m[i];
    const breached = isLong ? c.close < invalidationLevel : c.close > invalidationLevel;
    if (breached) {
      return {
        status: 'CANCELLED',
        reason: '1M bar closed past zone invalidation level before touch.',
      };
    }

    const touched = isLong
      ? c.low <= signal.zoneHigh && c.high >= signal.zoneLow
      : c.high >= signal.zoneLow && c.low <= signal.zoneHigh;

    if (touched) {
      touchIdx = i;
      break;
    }
  }

  if (touchIdx === -1) {
    return { status: 'WAITING_CHOH_OR_RETEST' };
  }

  // 2. Monitor from touchIdx onwards for 1M Sweep + CHoCH + Retest (Fib/BB/FVG) + BOS Market Entry
  let sweepIdx = -1;
  let sweepExtreme = isLong ? Infinity : -Infinity;
  let chochLevel = 0;
  let breakerHigh = 0;
  let breakerLow = 0;

  for (let i = touchIdx; i < window1m.length; i++) {
    const c = window1m[i];

    // Invalidation check
    const breached = isLong ? c.close < invalidationLevel : c.close > invalidationLevel;
    if (breached && sweepIdx === -1) {
      return {
        status: 'CANCELLED',
        reason: '1M bar closed through zone invalidation level before 1M CHoCH confirmation.',
      };
    }

    // A) Detect 1M Sweep
    if (sweepIdx === -1 && i >= touchIdx + 1) {
      const priorBars = window1m.slice(touchIdx, i);
      if (priorBars.length >= 1) {
        const range = c.high - c.low;
        if (range > 0) {
          if (isLong) {
            const priorLow = Math.min(...priorBars.map(b => b.low));
            if (c.low < priorLow) {
              const lowerWick = Math.min(c.open, c.close) - c.low;
              if (lowerWick / range >= 0.25 || c.close >= priorLow) {
                sweepIdx = i;
                sweepExtreme = c.low;
                chochLevel = Math.max(...priorBars.map(b => b.high));
                const bbCandle = priorBars.find(b => b.high === chochLevel) || c;
                breakerHigh = bbCandle.high;
                breakerLow = bbCandle.low;
              }
            }
          } else {
            const priorHigh = Math.max(...priorBars.map(b => b.high));
            if (c.high > priorHigh) {
              const upperWick = c.high - Math.max(c.open, c.close);
              if (upperWick / range >= 0.25 || c.close <= priorHigh) {
                sweepIdx = i;
                sweepExtreme = c.high;
                chochLevel = Math.min(...priorBars.map(b => b.low));
                const bbCandle = priorBars.find(b => b.low === chochLevel) || c;
                breakerHigh = bbCandle.high;
                breakerLow = bbCandle.low;
              }
            }
          }
        }
      }
    }

    // B) Sweep validity and CHoCH Displacement
    if (sweepIdx !== -1) {
      if (isLong ? c.low < sweepExtreme : c.high > sweepExtreme) {
        // Deeper sweep occurred: update sweep extreme and recalculate chochLevel / breaker block
        sweepExtreme = isLong ? c.low : c.high;
        sweepIdx = i;
        const priorBars = window1m.slice(touchIdx, i);
        chochLevel = isLong ? Math.max(...priorBars.map(b => b.high)) : Math.min(...priorBars.map(b => b.low));
        const bbCandle = priorBars.find(b => isLong ? b.high === chochLevel : b.low === chochLevel) || c;
        breakerHigh = bbCandle.high;
        breakerLow = bbCandle.low;
        continue;
      }

      const sweepViolated = isLong ? c.close < sweepExtreme : c.close > sweepExtreme;
      if (sweepViolated) {
        // Deeper sweep closed beyond extreme, reset sweep and continue
        sweepIdx = -1;
        sweepExtreme = isLong ? Infinity : -Infinity;
        continue;
      }

      // Check for 1M CHoCH (Character Change break)
      if (i > sweepIdx && i <= sweepIdx + 12) {
        const chochBroken = isLong ? c.close > chochLevel : c.close < chochLevel;
        if (chochBroken) {
          // CHoCH Confirmed! Structural impulse formed
          let chochImpulseHigh = isLong ? c.high : chochLevel;
          let chochImpulseLow = isLong ? chochLevel : c.low;

          // 2. Breaker Block level
          const breakerLevel = isLong ? breakerHigh : breakerLow;

          // 3. FVG from displacement
          let fvgLevel: number | undefined;
          if (i >= 2) {
            const prev2 = window1m[i - 2];
            if (isLong && c.low > prev2.high) {
              fvgLevel = c.low;
            } else if (!isLong && c.high < prev2.low) {
              fvgLevel = c.high;
            }
          }

          let retestAchieved = false;
          let retestExtreme = isLong ? Infinity : -Infinity;

          // Check subsequent 1M bars for Retest, then BOS
          for (let k = i + 1; k < window1m.length; k++) {
            const bar = window1m[k];

            // Invalidation: Price violates 1M sweep extreme stop before BOS
            const sweepBreached = isLong ? bar.close < sweepExtreme : bar.close > sweepExtreme;
            if (sweepBreached) {
              return {
                status: 'CANCELLED',
                reason: 'Price violated 1M sweep extreme stop before BOS confirmation.',
              };
            }

            // Step A: Waiting for Retest (Fib 0.5 / Breaker / FVG / iFVG)
            // Even if price continues to trend higher/lower for several hours before retesting,
            // the impulse expands dynamically until a retest into the discount/premium pool occurs.
            if (!retestAchieved) {
              if (isLong) {
                chochImpulseHigh = Math.max(chochImpulseHigh, bar.high);
              } else {
                chochImpulseLow = Math.min(chochImpulseLow, bar.low);
              }

              // Dynamic Fib 0.5 based on the full expanded impulse
              const dynamicFib50 = isLong
                ? sweepExtreme + (chochImpulseHigh - sweepExtreme) * 0.5
                : sweepExtreme - (sweepExtreme - chochImpulseLow) * 0.5;

              // Retest threshold: discount/premium mitigation level (Fib 0.5, Breaker, or FVG/iFVG)
              const dynamicRetestThreshold = isLong
                ? Math.max(dynamicFib50, breakerLevel, fvgLevel ?? 0)
                : Math.min(dynamicFib50, breakerLevel, fvgLevel ?? Infinity);

              const touchedRetest = isLong
                ? bar.low <= dynamicRetestThreshold && bar.low >= sweepExtreme
                : bar.high >= dynamicRetestThreshold && bar.high <= sweepExtreme;

              if (touchedRetest) {
                retestAchieved = true;
                retestExtreme = isLong ? bar.low : bar.high;
              }
              continue;
            }

            // Step B: Retest achieved, update retest pullback extreme
            if (isLong) {
              retestExtreme = Math.min(retestExtreme, bar.low);
            } else {
              retestExtreme = Math.max(retestExtreme, bar.high);
            }

            // Step C: BOS (Break of Structure) out of the retest -> Instant Market Order
            const bosConfirmed = isLong
              ? bar.close > chochImpulseHigh || bar.high > chochImpulseHigh
              : bar.close < chochImpulseLow || bar.low < chochImpulseLow;

            if (bosConfirmed) {
              // BOS CONFIRMED! INSTANT MARKET ENTRY!
              const entryPrice = bar.close;
              const stopLoss = isLong ? retestExtreme - buffer : retestExtreme + buffer;

              // Ensure valid risk distance
              if (isLong ? stopLoss >= entryPrice : stopLoss <= entryPrice) {
                continue;
              }

              return {
                status: 'FILLED',
                entryPrice,
                stopLoss,
                entryTimestamp: bar.timestamp,
                reason: '1M CHoCH -> Retest (Fib0.5/Breaker/FVG) -> BOS confirmed market entry.',
              };
            }
          }

          // If CHoCH happened and waiting for retest or BOS
          return { status: 'WAITING_CHOH_OR_RETEST' };
        }
      }
    }
  }

  return { status: 'WAITING_CHOH_OR_RETEST' };
}

export const evaluate1mChOChBreakerEntry = evaluate1mChochRetestBosEntry;

export class PaperOutcomeTracker {
  private static instance: PaperOutcomeTracker | null = null;

  private readonly config: PaperOutcomeTrackerConfig;
  private readonly statePath: string;
  private readonly evidenceStore: EvidenceStore;
  private readonly macroOutcomeStore: MacroOutcomeStore;
  private readonly signalLedger: FileSignalLedger;
  private readonly candleStore: CandleStore;
  private state: TrackerState;

  constructor(options?: {
    readonly statePath?: string;
    readonly evidenceStore?: EvidenceStore;
    readonly macroOutcomeStore?: MacroOutcomeStore;
    readonly signalLedger?: FileSignalLedger;
    readonly candleStore?: CandleStore;
    readonly config?: Partial<PaperOutcomeTrackerConfig>;
  }) {
    this.config = Object.freeze({ ...DEFAULT_CONFIG, ...(options?.config ?? {}) });
    this.statePath = options?.statePath ?? process.env.OUTCOME_LEDGER_PATH ?? (
      process.env.NODE_ENV === 'test'
        ? path.resolve(process.cwd(), 'tests', 'temp_evidence', 'active_outcomes.json')
        : path.resolve(process.cwd(), 'data', 'active_outcomes.json')
    );
    this.evidenceStore = options?.evidenceStore ?? new JsonlEvidenceStore();
    this.macroOutcomeStore = options?.macroOutcomeStore ?? new FileMacroOutcomeStore();
    this.signalLedger = options?.signalLedger ?? new FileSignalLedger();
    this.candleStore = options?.candleStore ?? new CandleStore(
      options?.statePath ? path.dirname(options.statePath) : undefined
    );
    this.state = this.loadState();
  }

  public static getInstance(options?: {
    readonly statePath?: string;
    readonly evidenceStore?: EvidenceStore;
    readonly macroOutcomeStore?: MacroOutcomeStore;
    readonly signalLedger?: FileSignalLedger;
    readonly candleStore?: CandleStore;
    readonly config?: Partial<PaperOutcomeTrackerConfig>;
  }): PaperOutcomeTracker {
    if (!PaperOutcomeTracker.instance) {
      PaperOutcomeTracker.instance = new PaperOutcomeTracker(options);
    }
    return PaperOutcomeTracker.instance;
  }

  public static resetInstance(): void {
    PaperOutcomeTracker.instance = null;
  }

  registerCandidate(
    candidate: NotificationCandidate,
    macroSnapshot?: MacroSnapshot,
    options?: { readonly isShadowCounterfactual?: boolean; readonly observedAtMs?: number }
  ): void {
    const signalId = candidate.signalId ?? candidate.uniqueKey;
    const existing = this.state.signals[signalId];
    if (existing && existing.status !== 'CLOSED') return;
    if (existing?.status === 'CLOSED') return;

    const zone = candidate.poiType === 'OB'
      ? { low: (candidate.poi as OrderBlock).low, high: (candidate.poi as OrderBlock).high }
      : { low: (candidate.poi as FVG).gapLow, high: (candidate.poi as FVG).gapHigh };
    const signalTimestamp = candidate.marketDataTimestamp ?? candidate.signalContext?.timestamp ?? Date.now();

    const registeredAt = options?.observedAtMs ?? Date.now();
    const snapshot = macroSnapshot ?? captureMacroSnapshot(candidate, registeredAt);

    // Ex-ante forecast horizon determined from timeframe structure at signal emission (NOT ex-post holding time)
    const plannedHoldingTimeMs = this.config.maxHoldBars * 15 * 60 * 1000;
    const exAnteForecastHorizon = classifyPlannedHorizon(plannedHoldingTimeMs);

    const macroAllowed = candidate.macroEvaluation?.allowed ?? !['VETO', 'WAIT'].includes(snapshot.macroAction);
    const isShadow = options?.isShadowCounterfactual ?? !macroAllowed;
    const macroGatingCohort: MacroGatingCohortType = macroAllowed
      ? 'MACRO_APPROVED'
      : 'MACRO_BLOCKED';
    const macroDecisionAtSignal = macroAllowed ? 'PROCEED'
      : snapshot.macroAction === 'WAIT' ? 'WAIT' : 'BLOCK';

    this.state.signals[signalId] = {
      signalId,
      symbol: candidate.symbol,
      direction: candidate.tradeDirection,
      signalTimestamp,
      poiType: candidate.poiType,
      grade: candidate.gradeResult?.grade ?? 'B',
      smcScore: candidate.gradeResult?.totalScore ?? 80,
      macroSnapshot: snapshot,
      liquidityMagnet: candidate.liquidityMagnet,
      opposingObstacle: candidate.opposingObstacle,
      zoneLow: zone.low,
      zoneHigh: zone.high,
      entryPrice: null,
      stopLoss: null,
      takeProfit: null,
      riskDistance: null,
      targetR: undefined,
      entryTriggeredAt: null,
      lastProcessedCandleTimestamp: signalTimestamp,
      beArmed: false,
      partialTpTaken: false,
      tp2Taken: false,
      trailingArmed: false,
      trailingStopR: undefined,
      maximumFavorableExcursion: 0,
      maximumAdverseExcursion: 0,
      status: 'WAITING_ENTRY',
      exAnteForecastHorizon,
      macroGatingCohort,
      macroDecisionAtSignal,
      isShadowCounterfactual: isShadow,
      ambiguousIntracandleConflict: false,
      signalGeneratedAt: new Date(registeredAt).toISOString(),
      signalAvailableAtMs: Math.max(signalTimestamp + 15 * 60000, registeredAt),
      candleClosedAt: new Date(signalTimestamp + 15 * 60000).toISOString(),
      plannedHoldingTimeMs,
      partialTpEnabled: Boolean(this.config.enablePartialTp),
      executionPolicyId: `paper-v3:strict-bar1:sl-first:plan-${candidate.expectancyPlan?.version ?? 'fallback'}${candidate.expectancyPlan?.version === 'v1.2' ? ':fixed-entry-band:closed-m15' : ''}:${JSON.stringify(this.config)}`,
      executionConfig: this.config,
      plannedStopLoss: candidate.expectancyPlan?.version === 'v1.1' || candidate.expectancyPlan?.version === 'v1.2' ? candidate.expectancyPlan.stopLoss : undefined,
      plannedTakeProfit: candidate.expectancyPlan?.version === 'v1.1' || candidate.expectancyPlan?.version === 'v1.2' ? candidate.expectancyPlan.tp2.price : undefined,
      plannedEntryRange: candidate.expectancyPlan?.entryRange ?? undefined,
    };
    this.persist();

    // Record base SIGNAL_ISSUED
    recordSignalFlowEvent('PAPER_REGISTERED', { signalId, symbol: candidate.symbol,
      poiId: candidate.dedupeKey ?? candidate.uniqueKey, signalGeneratedAt: new Date(registeredAt).toISOString(),
      executionPolicyId: this.state.signals[signalId].executionPolicyId, macroAllowed,
      plan: candidate.expectancyPlan ?? null, macroSnapshot: snapshot });
    void this.signalLedger.ensureSignalIssued({
      signalId,
      symbol: candidate.symbol,
      timeframe: '15m',
      direction: candidate.tradeDirection,
      poiType: candidate.poiType,
      signalTimestamp,
      marketDataTimestamp: candidate.marketDataTimestamp ?? null,
      observedMarketPrice: candidate.currentPrice ?? zone.high,
      poiFormedTimestamp: candidate.poiFormedTimestamp ?? signalTimestamp,
      zoneLow: zone.low,
      zoneHigh: zone.high,
      grade: candidate.gradeResult?.grade ?? 'UNKNOWN',
      score: candidate.gradeResult?.totalScore ?? 0,
      entryAllowed: candidate.gradeResult?.entryAllowed ?? true,
      macro: snapshot ? {
        allowed: macroAllowed,
        action: snapshot.macroAction,
        mappedMacroKey: candidate.symbol,
        tradeDirection: candidate.tradeDirection,
        macroBias: snapshot.macroBias,
        primaryRegime: snapshot.primaryRegime,
        riskMultiplier: snapshot.riskMultiplier,
        macroGateMultiplier: snapshot.macroGateMultiplier,
        begonyaScore: snapshot.begonyaScore,
        scoreTier: snapshot.scoreTier,
      } : null,
    }).catch(err => {
      console.warn(`[PaperOutcomeTracker] Ledger ensureSignalIssued failed for ${signalId}:`, err);
    });
  }

  update(symbol: string, candles: readonly StoredCandle[]): void {
    if (candles.length === 0) return;

    let changed = false;
    for (const signal of Object.values(this.state.signals)) {
      if (signal.symbol !== symbol || signal.status === 'CLOSED') continue;

      const newCandles = candles
        .filter(candle => candle.timestamp > signal.lastProcessedCandleTimestamp &&
          candle.timestamp >= (signal.signalAvailableAtMs ?? signal.signalTimestamp) &&
          (!signal.executionPolicyId?.includes('plan-v1.2') || candle.timestamp + 15 * 60_000 <= Date.now()))
        .sort((a, b) => a.timestamp - b.timestamp);

      for (const candle of newCandles) {
        const result = this.processCandle(signal, candle);
        signal.lastProcessedCandleTimestamp = Math.max(signal.lastProcessedCandleTimestamp, candle.timestamp);
        changed = changed || result.changed;
        if (result.closed) break;
      }
    }

    if (changed) this.persist();
  }

  get(signalId: string): TrackedSignal | undefined {
    return this.state.signals[signalId];
  }

  listOpen(): readonly TrackedSignal[] {
    return Object.freeze(Object.values(this.state.signals).filter(signal => signal.status !== 'CLOSED'));
  }

  private processCandle(signal: TrackedSignal, candle: StoredCandle): { changed: boolean; closed: boolean } {
    const config = signal.executionConfig ?? this.config;
    if (signal.status === 'WAITING_ENTRY') {
      if (candle.timestamp - signal.signalTimestamp >= config.entryExpiryMs) {
        this.close(signal, 'EXPIRED', candle.timestamp, 'Entry zone was not triggered before the configured entry window expired.');
        return { changed: true, closed: true };
      }

      const range = signal.plannedEntryRange;
      if (signal.executionPolicyId?.includes('plan-v1.2') &&
          (signal.direction === 'long' ? candle.close < signal.zoneLow : candle.close > signal.zoneHigh)) {
        this.close(signal, 'CANCELLED', candle.timestamp, 'Completed M15 close invalidated the original POI before paper entry.');
        return { changed: true, closed: true };
      }
      const entryLow = range?.low ?? signal.zoneLow;
      const entryHigh = range?.high ?? signal.zoneHigh;
      if (!touchesZoneWithSpread(candle, entryLow, entryHigh, signal.direction, signal.symbol)) {
        return { changed: false, closed: false };
      }

      // Approach Velocity Guard: If candle sliced through without entry confirmation, order was never filled!
      // Must NOT record a filled -1R loss for an unfilled/cancelled setup.
      if (isSliceThroughCandle(signal.direction, candle, signal.zoneLow, signal.zoneHigh)) {
        this.close(
          signal,
          'CANCELLED',
          candle.timestamp,
          'Entry zone sliced through aggressively on entry candle without structural rejection (Approach Velocity breach).'
        );
        return { changed: true, closed: true };
      }

      // Check for 1M CHoCH + Breaker Block Entry if 1M candles are available
      const candles1m = this.candleStore.getCandles(signal.symbol as any, '1m');
      let entryPrice: number;
      let stopLoss: number;
      let entryTimestamp = candle.timestamp;

      if (candles1m && candles1m.length > 0) {
        const breakerEval = evaluate1mChOChBreakerEntry(signal, candle, candles1m);
        if (breakerEval.status === 'CANCELLED') {
          this.close(signal, 'CANCELLED', candle.timestamp, breakerEval.reason ?? '1M confirmation failed.');
          return { changed: true, closed: true };
        }
        if (breakerEval.status !== 'FILLED' || breakerEval.entryPrice === undefined || breakerEval.stopLoss === undefined) {
          // Do not place blind limit entry on the box! Wait for 1M CHoCH and Breaker Block retest.
          return { changed: false, closed: false };
        }
        entryPrice = breakerEval.entryPrice;
        stopLoss = breakerEval.stopLoss;
        entryTimestamp = breakerEval.entryTimestamp ?? candle.timestamp;
      } else {
        // Fallback for environments / unit tests without 1M candle files
        const hasReaction = evaluateEntryCandleReaction(signal.direction, candle, signal.zoneLow, signal.zoneHigh);
        if (!hasReaction) {
          const breached = signal.direction === 'long' ? candle.close < signal.zoneLow : candle.close > signal.zoneHigh;
          if (breached) {
            this.close(signal, 'CANCELLED', candle.timestamp, 'Entry candle breached zone without rejection wick or absorption reaction.');
            return { changed: true, closed: true };
          }
          return { changed: false, closed: false };
        }

        entryPrice = resolveEntryPrice(signal.direction, entryLow, entryHigh, candle.open, signal.poiType);
        // A touch of part of the box is not proof that the selected paper entry traded.
        if (range && (entryPrice < candle.low || entryPrice > candle.high)) return { changed: false, closed: false };
        const buffer = calculateAssetCalibratedStopBuffer(signal.symbol, signal.zoneLow, signal.zoneHigh);
        stopLoss = signal.plannedStopLoss ?? (signal.direction === 'long' ? signal.zoneLow - buffer : signal.zoneHigh + buffer);
      }
      if (signal.direction === 'long' ? stopLoss >= entryPrice : stopLoss <= entryPrice) {
        this.close(signal, 'CANCELLED', candle.timestamp, 'Planned stop is no longer on the risk side of the simulated entry.');
        return { changed: true, closed: true };
      }
      const rawRiskDistance = Math.abs(entryPrice - stopLoss);
      // R must use the actual distance to the structural stop.
      const riskDistance = rawRiskDistance;

      if (!Number.isFinite(riskDistance) || riskDistance <= 0) {
        this.close(signal, 'UNKNOWN', candle.timestamp, 'Invalid synthetic risk distance prevented deterministic outcome calculation.');
        return { changed: true, closed: true };
      }
      const initialCosts = estimateDynamicTransactionCost({
        symbol: signal.symbol, riskDistance, entryPrice,
        vixLevel: signal.macroSnapshot?.vixLevel,
        newsFreezeActive: signal.macroSnapshot?.newsFreezeActive,
        minutesToNewsEvent: signal.macroSnapshot?.minutesToNewsEvent,
      });
      const entryCostDistance = Math.max(range?.nominalCostDistance ?? 0,
        initialCosts.spreadDistance + initialCosts.slippageDistance + initialCosts.commissionDistance);
      if (range && (signal.direction === 'long' ? range.targetPrice - entryPrice : entryPrice - range.targetPrice)
          - entryCostDistance < range.minimumNetRR * (riskDistance + entryCostDistance))
        return { changed: false, closed: false };

      const targetSelection = selectPaperTarget({
        entryPrice,
        stopLossPrice: stopLoss,
        tradeDirection: signal.direction,
        symbol: signal.symbol,
        liquidityMagnet: signal.liquidityMagnet,
        opposingObstacle: signal.opposingObstacle,
      });

      const targetR = signal.plannedTakeProfit !== undefined
        ? (signal.direction === 'long' ? signal.plannedTakeProfit - entryPrice : entryPrice - signal.plannedTakeProfit) / riskDistance
        : Math.max(2.0, Math.min(5.0, targetSelection.targetR));
      if (!Number.isFinite(targetR) || targetR <= 0) {
        this.close(signal, 'CANCELLED', candle.timestamp, 'Planned target is no longer on the reward side of the simulated entry.');
        return { changed: true, closed: true };
      }
      const takeProfit = signal.direction === 'long'
        ? entryPrice + riskDistance * targetR
        : entryPrice - riskDistance * targetR;

      signal.entryPrice = entryPrice;
      signal.stopLoss = stopLoss;
      signal.takeProfit = takeProfit;
      signal.riskDistance = riskDistance;
      signal.targetR = targetR;
      signal.entryTriggeredAt = entryTimestamp;
      signal.status = 'OPEN';
      recordSignalFlowEvent('PAPER_ENTERED', { signalId: signal.signalId, symbol: signal.symbol,
        entryTimestamp, entryPrice, stopLoss, takeProfit, riskDistance,
        executionPolicyId: signal.executionPolicyId });

      void this.signalLedger.recordEntry(signal.signalId, {
        executionSource: 'PAPER',
        entryTimestamp,
        entryPrice,
        brokerOrderId: null,
        positionId: null,
        slippageBps: initialCosts.slippageBps,
      }).catch(err => {
        console.warn(`[PaperOutcomeTracker] Ledger recordEntry failed for ${signal.signalId}:`, err);
      });

      const exit = evaluateOpenCandle(signal, candle, true, config);
      if (exit) {
        this.close(signal, exit.type, candle.timestamp, exit.reason);
        return { changed: true, closed: true };
      }
      return { changed: true, closed: false };
    }

    if (signal.status !== 'OPEN' || signal.entryPrice === null || signal.stopLoss === null || signal.takeProfit === null || signal.riskDistance === null) {
      return { changed: false, closed: false };
    }

    const favorable = signal.direction === 'long'
      ? Math.max(0, candle.high - signal.entryPrice)
      : Math.max(0, signal.entryPrice - candle.low);
    const rawAdverse = signal.direction === 'long'
      ? Math.max(0, signal.entryPrice - candle.low)
      : Math.max(0, candle.high - signal.entryPrice);
    const isPartialTpActive = signal.partialTpEnabled ?? Boolean(config.enablePartialTp);
    const partialTpTarget = config.partialTpAtR ?? 1.0;
    const isTieredTrailing = config.enableTieredTrailing ?? true;
    const tp2Target = config.tp2AtR ?? 2.0;

    let activeStop: number;
    if (signal.trailingArmed && signal.trailingStopR !== undefined) {
      activeStop = signal.direction === 'long'
        ? signal.entryPrice + signal.riskDistance * signal.trailingStopR
        : signal.entryPrice - signal.riskDistance * signal.trailingStopR;
    } else if (signal.beArmed) {
      activeStop = signal.entryPrice;
    } else {
      activeStop = signal.stopLoss;
    }

    const stoppedInCandle = signal.direction === 'long' ? candle.low <= activeStop : candle.high >= activeStop;
    // Stop-bar favorable extremes may occur after the position was closed.
    if (!stoppedInCandle) signal.maximumFavorableExcursion = Math.max(signal.maximumFavorableExcursion, favorable / signal.riskDistance);
    signal.maximumAdverseExcursion = Math.max(signal.maximumAdverseExcursion, Math.min(rawAdverse / signal.riskDistance, 1));
    const favorableR = favorable / signal.riskDistance;

    if (isPartialTpActive && !stoppedInCandle && !signal.partialTpTaken && favorableR >= partialTpTarget) {
      signal.partialTpTaken = true;
    }

    // Evaluate exit on candle first to prevent same-candle whipsaw from being marked as BE when hitting SL on the very same candle
    const exit = evaluateOpenCandle(signal, candle, false, config);
    if (exit) {
      this.close(signal, exit.type, candle.timestamp, exit.reason);
      return { changed: true, closed: true };
    }

    // Arm BE only if the candle closed or progressed favorably without hitting SL first
    if (!signal.beArmed && favorableR >= (config.breakEvenAtR - 1e-6)) {
      signal.beArmed = true;
      signal.partialTpTaken = true;
    }

    // Arm Trailing Stop after reaching 2.0R (TP2)
    if (isTieredTrailing && favorableR >= (tp2Target - 1e-6)) {
      signal.tp2Taken = true;
      signal.trailingArmed = true;
      const currentTrailingStopR = Math.max(1.5, favorableR - 0.5);
      signal.trailingStopR = Math.max(signal.trailingStopR ?? 1.5, currentTrailingStopR);
    } else if (signal.trailingArmed) {
      const currentTrailingStopR = favorableR - 0.5;
      signal.trailingStopR = Math.max(signal.trailingStopR ?? 1.5, currentTrailingStopR);
    }

    const maxHoldMs = config.maxHoldBars * 15 * 60 * 1000;
    if (signal.entryTriggeredAt !== null && candle.timestamp - signal.entryTriggeredAt >= maxHoldMs) {
      this.close(signal, 'EXPIRED', candle.timestamp, 'Maximum configured holding period elapsed; outcome unresolved without an observed exit.');
      return { changed: true, closed: true };
    }

    return { changed: true, closed: false };
  }

  private close(signal: TrackedSignal, outcome: PaperOutcomeType, timestamp: number, reason: string): void {
    const config = signal.executionConfig ?? this.config;
    signal.status = 'CLOSED';
    signal.outcome = outcome;
    signal.exitTimestamp = timestamp;
    signal.exitReason = reason;

    const isFilledTrade = signal.entryTriggeredAt !== null;
    const exitPrice = resolveSyntheticExitPrice(signal, outcome);
    const targetMultiplier = signal.targetR ?? config.riskReward;
    const isPartialTpActive = signal.partialTpEnabled ?? Boolean(config.enablePartialTp);
    const partialRatio = config.partialTpRatio ?? 0.5;
    const partialR = config.partialTpAtR ?? 1.2;

    // Realized R with Tiered TP + Trailing Stop and Partial TP support:
    let rrAchieved: number | null = null;
    if (isFilledTrade) {
      if (outcome === 'TP') {
        if (signal.trailingArmed && signal.trailingStopR !== undefined) {
          // Tiered TP: 50% at 1.0R (+0.50R) + 25% at 2.0R (+0.50R) + 25% at trailing stop
          rrAchieved = Number((0.50 * 1.0 + 0.25 * 2.0 + 0.25 * signal.trailingStopR).toFixed(2));
        } else if (isPartialTpActive && signal.partialTpTaken) {
          rrAchieved = Number((partialRatio * partialR + (1 - partialRatio) * targetMultiplier).toFixed(2));
        } else {
          rrAchieved = targetMultiplier;
        }
      } else if (outcome === 'BE') {
        if (isPartialTpActive && signal.partialTpTaken) {
          // 50% profit booked at 1.0R (+0.50R), remaining 50% closed at BE (0.0R) -> +0.50R net realized
          rrAchieved = Number((partialRatio * partialR).toFixed(2));
        } else {
          rrAchieved = 0;
        }
      } else if (outcome === 'SL') {
        rrAchieved = (isPartialTpActive && signal.partialTpTaken)
          ? Number((partialRatio * partialR - (1 - partialRatio) * 1.0).toFixed(2))
          : -1;
      }
    }

    const holdingTimeMs = isFilledTrade ? Math.max(0, timestamp - signal.entryTriggeredAt!) : null;

    // Realized holding duration ex-post
    let realizedHoldingDuration: ForecastHorizonType | undefined;
    if (holdingTimeMs !== null) {
      realizedHoldingDuration = holdingTimeMs < 4 * 3600 * 1000
        ? 'SCALP_INTRADAY'
        : (holdingTimeMs <= 24 * 3600 * 1000 ? 'SWING_4H_24H' : 'MULTI_DAY');
    }

    // Dynamic cost calculation (costs only apply to filled trades)
    const snapshot = signal.macroSnapshot ?? createFallbackMacroSnapshot(signal.symbol, signal.direction, signal.signalTimestamp);
    const dynamicCosts = isFilledTrade
      ? estimateDynamicTransactionCost({
          symbol: signal.symbol,
          riskDistance: signal.riskDistance ?? 0,
          entryPrice: signal.entryPrice,
          vixLevel: snapshot.vixLevel,
          newsFreezeActive: snapshot.newsFreezeActive,
          minutesToNewsEvent: snapshot.minutesToNewsEvent,
        })
      : {
          spreadDistance: 0,
          slippageDistance: 0,
          commissionDistance: 0,
          spreadCostR: 0,
          slippageCostR: 0,
          commissionCostR: 0,
          totalCostR: 0,
          slippageBps: 0,
          spreadPips: 0,
        };

    const netRealizedR = rrAchieved !== null
      ? Math.round((rrAchieved - dynamicCosts.totalCostR) * 100) / 100
      : null;

    // 1. Durably update Signal Ledger
    if (isFilledTrade) {
      const exitOutcome = outcome === 'TP' ? 'TAKE_PROFIT'
        : outcome === 'SL' ? 'STOP_LOSS'
        : outcome === 'BE' ? 'BREAK_EVEN'
        : outcome === 'EXPIRED' ? 'EXPIRED'
        : outcome === 'CANCELLED' ? 'CANCELLED'
        : 'UNKNOWN';

      void this.signalLedger.recordExit(signal.signalId, {
        executionSource: 'PAPER',
        exitTimestamp: timestamp,
        exitPrice,
        outcome: exitOutcome,
        realizedR: rrAchieved,
        holdingTimeMs,
        slippageBps: dynamicCosts.slippageBps,
      }).catch(err => {
        console.warn(`[PaperOutcomeTracker] Ledger recordExit failed for ${signal.signalId}:`, err);
      });
    } else {
      void this.signalLedger.recordCancelled(signal.signalId, timestamp, reason).catch(err => {
        console.warn(`[PaperOutcomeTracker] Ledger recordCancelled failed for ${signal.signalId}:`, err);
      });
    }

    // 2. Append enriched Macro Outcome Evidence Record (Schema v2)
    const executionSource: 'TEST' | 'PAPER' | 'LIVE' = process.env.NODE_ENV === 'test'
      ? 'TEST'
      : 'PAPER';

    const macroOutcomeRecord: MacroOutcomeEvidenceRecord = {
      schemaVersion: 2,
      signalId: signal.signalId,
      symbol: signal.symbol,
      direction: signal.direction,
      poiType: signal.poiType ?? 'OB',
      grade: signal.grade ?? 'B',
      smcScore: signal.smcScore ?? 80,
      signalTimestamp: signal.signalTimestamp,
      entryTimestamp: signal.entryTriggeredAt,
      exitTimestamp: timestamp,
      holdingTimeMs,
      outcome,
      realizedR: rrAchieved,
      entryPrice: signal.entryPrice,
      exitPrice,
      stopLoss: signal.stopLoss,
      takeProfit: signal.takeProfit,
      riskDistance: signal.riskDistance,
      maximumFavorableExcursion: signal.maximumFavorableExcursion,
      maximumAdverseExcursion: signal.maximumAdverseExcursion,
      exitReason: reason,
      macroSnapshot: snapshot,

      executionSource,
      entryConfirmed: isFilledTrade,
      fillModel: 'CONSERVATIVE_SL_FIRST',
      spreadCostR: dynamicCosts.spreadCostR,
      slippageCostR: dynamicCosts.slippageCostR,
      commissionCostR: dynamicCosts.commissionCostR,
      totalCostR: dynamicCosts.totalCostR,
      netRealizedR,
      assetClass: detectAssetClass(signal.symbol),
      exAnteForecastHorizon: signal.exAnteForecastHorizon ?? 'UNKNOWN',
      realizedHoldingDuration,
      macroGatingCohort: signal.macroGatingCohort ?? 'SMC_ONLY',
      macroDecisionAtSignal: signal.macroDecisionAtSignal ?? 'PROCEED',

      signalGeneratedAt: signal.signalGeneratedAt ?? new Date(signal.signalTimestamp).toISOString(),
      candleClosedAt: signal.candleClosedAt ?? new Date(signal.signalTimestamp + 15 * 60000).toISOString(),
      entryTriggeredAt: signal.entryTriggeredAt ? new Date(signal.entryTriggeredAt).toISOString() : null,
      exitOccurredAt: new Date(timestamp).toISOString(),
      recordedAt: new Date().toISOString(),
      pipelineLatencyMs: signal.signalGeneratedAt && signal.candleClosedAt
        ? Math.max(0, Date.parse(signal.signalGeneratedAt) - Date.parse(signal.candleClosedAt)) : null,
      decisionEngineVersion: 'paper-measurement-v3',
      ambiguousIntracandleConflict: signal.ambiguousIntracandleConflict,
      measurementVersion: signal.executionPolicyId ? 3 : 2,
      executionPolicyId: signal.executionPolicyId,
      plannedHoldingTimeMs: signal.plannedHoldingTimeMs,
      costModel: 'ESTIMATED',
      evidenceScope: 'SMC_PAPER_WITH_ECONOMIC_MACRO',
    };

    recordSignalFlowEvent('PAPER_CLOSED', macroOutcomeRecord);
    void this.macroOutcomeStore.appendRecord(macroOutcomeRecord).catch(error => {
      console.warn(`[PaperOutcomeTracker] Macro outcome evidence write failed for ${signal.signalId}:`, error);
    });

    // 3. Append legacy outcome evidence
    void this.evidenceStore.appendOutcomeEvidence({
      evidenceSchemaVersion: 1,
      signalId: signal.signalId,
      appendedAt: new Date(timestamp).toISOString(),
      outcome: {
        type: (outcome === 'CANCELLED' ? 'UNKNOWN' : outcome) as any,
        holdingTimeMs,
        rrAchieved,
        maximumFavorableExcursion: signal.maximumFavorableExcursion,
        maximumAdverseExcursion: signal.maximumAdverseExcursion,
        exitTimestamp: timestamp,
        exitReason: reason,
      },
    }).catch(error => {
      console.warn(`[PaperOutcomeTracker] Outcome evidence write failed for ${signal.signalId}:`, error);
    });
  }

  private loadState(): TrackerState {
    try {
      if (!fs.existsSync(this.statePath)) {
        return { version: 1, signals: {} };
      }
      const raw = fs.readFileSync(this.statePath, 'utf8');
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object' && parsed.signals) {
        return parsed as TrackerState;
      }
      return { version: 1, signals: {} };
    } catch {
      return { version: 1, signals: {} };
    }
  }

  private persist(): void {
    atomicWriteFileSync(this.statePath, JSON.stringify(this.state, null, 2), 'utf8');
  }
}

function resolveEntryPrice(
  direction: Direction,
  zoneLow: number,
  zoneHigh: number,
  candleOpen: number,
  poiType?: 'OB' | 'FVG'
): number {
  if (poiType === 'FVG') {
    // FVG optimal fill: enter at proximal gap boundary for faster fills and less expiry
    return direction === 'long' ? zoneHigh : zoneLow;
  }
  if (direction === 'long') {
    if (candleOpen >= zoneHigh) return zoneHigh;
    if (candleOpen <= zoneLow) return (zoneLow + zoneHigh) / 2;
  } else {
    if (candleOpen <= zoneLow) return zoneLow;
    if (candleOpen >= zoneHigh) return (zoneLow + zoneHigh) / 2;
  }
  return (zoneLow + zoneHigh) / 2;
}

function resolveSyntheticExitPrice(signal: TrackedSignal, outcome: PaperOutcomeType): number | null {
  if (outcome === 'TP') {
    if (signal.trailingArmed && signal.trailingStopR !== undefined && signal.riskDistance !== null && signal.entryPrice !== null) {
      return signal.direction === 'long'
        ? signal.entryPrice + signal.riskDistance * signal.trailingStopR
        : signal.entryPrice - signal.riskDistance * signal.trailingStopR;
    }
    return signal.takeProfit;
  }
  if (outcome === 'SL') return signal.stopLoss;
  if (outcome === 'BE') return signal.entryPrice;
  return null;
}

function evaluateOpenCandle(
  signal: TrackedSignal,
  candle: StoredCandle,
  entryCandle: boolean,
  config: PaperOutcomeTrackerConfig,
): { type: PaperOutcomeType; reason: string; ambiguousConflict?: boolean } | null {
  if (signal.entryPrice === null || signal.stopLoss === null || signal.takeProfit === null || signal.riskDistance === null) return null;

  let activeStop: number;
  if (signal.trailingArmed && signal.trailingStopR !== undefined) {
    activeStop = signal.direction === 'long'
      ? signal.entryPrice + signal.riskDistance * signal.trailingStopR
      : signal.entryPrice - signal.riskDistance * signal.trailingStopR;
  } else if (signal.beArmed) {
    activeStop = signal.entryPrice;
  } else {
    activeStop = signal.stopLoss;
  }

  const hitsStop = signal.direction === 'long' ? candle.low <= activeStop : candle.high >= activeStop;
  const hitsTP = signal.direction === 'long' ? candle.high >= signal.takeProfit : candle.low <= signal.takeProfit;

  if (hitsTP && hitsStop) {
    // Institutional conservative execution rule: SL / Stop assumed hit first during high-volatility intra-candle whipsaw
    signal.ambiguousIntracandleConflict = true;
    return {
      type: signal.trailingArmed ? 'TP' : (signal.beArmed ? 'BE' : 'SL'),
      reason: 'Intra-candle conflict: TP and Stop both within candle range. Applied conservative worst-case stop execution.',
      ambiguousConflict: true,
    };
  }

  if (hitsStop) {
    if (signal.trailingArmed) {
      return {
        type: 'TP',
        reason: `Trailing stop hit at +${signal.trailingStopR?.toFixed(2)}R after reaching 2.0R.`,
      };
    }
    if (signal.beArmed) {
      return {
        type: 'BE',
        reason: 'Break-even stop was hit after 1.0R was reached.',
      };
    }
    return {
      type: 'SL',
      reason: 'Synthetic stop-loss reached before break-even activation.',
    };
  }

  const isTieredTrailing = config.enableTieredTrailing ?? true;
  // If not using tiered trailing, take standard target profit
  if (!isTieredTrailing && hitsTP && !entryCandle) {
    return { type: 'TP', reason: `Synthetic take-profit reached at ${signal.targetR ?? config.riskReward}R (Liquidity Target).` };
  }

  return null;
}
