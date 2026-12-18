import * as fs from 'fs';
import * as path from 'path';
import { atomicWriteFileSync } from './atomicFile';
import { StoredCandle } from './candleStore';
import type { NotificationCandidate } from './pipeline';
import { Candle, FVG, OrderBlock } from '../src/types';
import { getPipSize } from '../src/assetMetrics';
import { selectPaperTarget } from '../src/paperOutcomeTracker';
import {
  DEFAULT_USER_SHADOW_CONFIG,
  UserShadowConfig,
  UserShadowOutcome,
  UserShadowPhase,
  UserShadowSignalContext,
  UserShadowSnapshot,
  UserShadowStateMachine,
} from '../src/userShadowExecutionEngine';

export interface UserShadowTrackedSignal {
  readonly context: UserShadowSignalContext;
  snapshot: UserShadowSnapshot;
  registeredAtMs: number;
  signalTimestamp: number;
  lastProcessed15mTimestamp: number;
  lastProcessed1mTimestamp: number;
  candles15m: Candle[];
  candles1m: Candle[];
}

export interface UserShadowPortfolioSummary {
  readonly currentBalanceUsd: number;
  readonly netRealizedR: number;
  readonly netRealizedPnlUsd: number;
  readonly totalSignals: number;
  readonly activeWatches: number;
  readonly openPositions: number;
  readonly closedTrades: number;
  readonly winsCount: number;
  readonly lossesCount: number;
  readonly cancelledBelow2RCount: number;
  readonly expiredCount: number;
  readonly invalidatedCount: number;
  readonly winRatePct: number;
}

export interface UserShadowPortfolioReport {
  readonly version: 1;
  readonly updatedAt: string;
  readonly accountConfig: UserShadowConfig;
  readonly summary: UserShadowPortfolioSummary;
  readonly signals: Record<string, UserShadowTrackedSignal>;
}

interface PersistedPortfolioState {
  version: 1;
  accountConfig: UserShadowConfig;
  signals: Record<string, UserShadowTrackedSignal>;
}

const MAX_ACTIVE_CANDLES_1M = 4320;
const MAX_ACTIVE_CANDLES_15M = 400;

export class UserShadowPortfolioTracker {
  private static instance: UserShadowPortfolioTracker | null = null;

  private readonly config: UserShadowConfig;
  private readonly statePath: string | null;
  private readonly ledgerPath: string | null;
  private readonly machines = new Map<string, UserShadowStateMachine>();
  private state: PersistedPortfolioState;

  constructor(options?: {
    readonly statePath?: string | null;
    readonly ledgerPath?: string | null;
    readonly config?: Partial<UserShadowConfig>;
  }) {
    const initialCapital = options?.config?.initialCapitalUsd ?? DEFAULT_USER_SHADOW_CONFIG.initialCapitalUsd;
    const riskPct = options?.config?.riskPerTradePct ?? DEFAULT_USER_SHADOW_CONFIG.riskPerTradePct;
    const riskUsd = Number(((initialCapital * riskPct) / 100).toFixed(2));

    this.config = Object.freeze({
      ...DEFAULT_USER_SHADOW_CONFIG,
      ...(options?.config ?? {}),
      initialCapitalUsd: initialCapital,
      riskPerTradePct: riskPct,
      riskPerTradeUsd: options?.config?.riskPerTradeUsd ?? riskUsd,
      executionMode: 'SHADOW_PAPER_ONLY',
      realBrokerExecutionAllowed: false,
    });

    const isTest = process.env.NODE_ENV === 'test';
    this.statePath = options?.statePath !== undefined
      ? options.statePath
      : (process.env.USER_SHADOW_PORTFOLIO_PATH ?? (isTest ? null : path.resolve(process.cwd(), 'data', 'user_shadow_portfolio.json')));

    this.ledgerPath = options?.ledgerPath !== undefined
      ? options.ledgerPath
      : (process.env.USER_SHADOW_LEDGER_PATH ?? (isTest ? null : path.resolve(process.cwd(), 'evidence', 'user_shadow_ledger.jsonl')));

    this.state = this.loadState();
    this.rebuildActiveMachines();
  }

  public static getInstance(options?: {
    readonly statePath?: string | null;
    readonly ledgerPath?: string | null;
    readonly config?: Partial<UserShadowConfig>;
  }): UserShadowPortfolioTracker {
    if (!UserShadowPortfolioTracker.instance) {
      UserShadowPortfolioTracker.instance = new UserShadowPortfolioTracker(options);
    }
    return UserShadowPortfolioTracker.instance;
  }

  public static resetInstance(): void {
    UserShadowPortfolioTracker.instance = null;
  }

  /** Registers a qualifying 15M signal into the Shadow Paper Trading portfolio. */
  public registerCandidate(
    candidate: NotificationCandidate,
    options?: { readonly observedAtMs?: number }
  ): boolean {
    const signalId = candidate.signalId ?? candidate.uniqueKey;
    if (this.state.signals[signalId]) {
      return false;
    }

    const zone = candidate.poiType === 'OB'
      ? { low: (candidate.poi as OrderBlock).low, high: (candidate.poi as OrderBlock).high }
      : { low: (candidate.poi as FVG).gapLow, high: (candidate.poi as FVG).gapHigh };

    const signalTimestamp = candidate.marketDataTimestamp ?? candidate.signalContext?.timestamp ?? Date.now();
    const registeredAtMs = options?.observedAtMs ?? Date.now();
    const pipSize = getPipSize(candidate.symbol);
    const targetLiquidityPrice = resolveTargetLiquidityPrice(candidate, zone, pipSize);

    const context: UserShadowSignalContext = {
      signalId,
      symbol: candidate.symbol,
      direction: candidate.tradeDirection,
      poiType: candidate.poiType,
      zoneLow: zone.low,
      zoneHigh: zone.high,
      targetLiquidityPrice,
      pipSize,
      stopBufferPips: 1.5,
      createdAtMs: registeredAtMs,
    };

    const machine = new UserShadowStateMachine(context, this.config);
    this.machines.set(signalId, machine);

    this.state.signals[signalId] = {
      context,
      snapshot: machine.getSnapshot(),
      registeredAtMs,
      signalTimestamp,
      lastProcessed15mTimestamp: signalTimestamp,
      lastProcessed1mTimestamp: signalTimestamp,
      candles15m: [],
      candles1m: [],
    };

    this.persist();
    this.appendLedgerEvent('SIGNAL_REGISTERED', signalId, candidate.symbol, {
      direction: candidate.tradeDirection,
      poiType: candidate.poiType,
      zoneLow: zone.low,
      zoneHigh: zone.high,
      targetLiquidityPrice,
      executionMode: this.config.executionMode,
      realBrokerExecutionAllowed: this.config.realBrokerExecutionAllowed,
      riskPerTradeUsd: this.config.riskPerTradeUsd,
    });

    return true;
  }

  /** Feeds closed 15M candles to active ambush/monitoring setups for sweep & TTL tracking. */
  public on15mCandles(
    symbol: string,
    candles15m: readonly StoredCandle[],
    options?: { readonly nowMs?: number }
  ): void {
    if (candles15m.length === 0) return;

    const nowMs = options?.nowMs ?? Date.now();
    let changed = false;

    for (const entry of Object.values(this.state.signals)) {
      if (entry.context.symbol !== symbol) continue;
      if (isTerminalPhase(entry.snapshot.phase) || entry.snapshot.phase === 'OPEN') continue;

      const machine = this.getOrCreateMachine(entry);
      const new15m = candles15m
        .filter(
          c =>
            c.timestamp > entry.lastProcessed15mTimestamp &&
            c.timestamp > entry.signalTimestamp &&
            c.timestamp + 15 * 60_000 <= nowMs
        )
        .sort((a, b) => a.timestamp - b.timestamp);

      for (const c of new15m) {
        const before = machine.getSnapshot();
        machine.notify15mCandle(c);
        const after = machine.getSnapshot();

        entry.lastProcessed15mTimestamp = Math.max(entry.lastProcessed15mTimestamp, c.timestamp);
        entry.candles15m.push(stripCandle(c));
        if (entry.candles15m.length > MAX_ACTIVE_CANDLES_15M) {
          entry.candles15m = entry.candles15m.slice(-MAX_ACTIVE_CANDLES_15M);
        }
        entry.snapshot = after;
        changed = true;

        this.emitTransitionEvents(entry, before, after, c.timestamp);
        if (machine.isTerminal()) {
          this.compactTerminalCandles(entry);
          break;
        }
      }
    }

    if (changed) this.persist();
  }

  /** Feeds closed 1M candles to active/open shadow positions & monitors. */
  public on1mCandles(
    symbol: string,
    candles1m: readonly Candle[],
    options?: { readonly nowMs?: number }
  ): void {
    if (candles1m.length === 0) return;

    const nowMs = options?.nowMs ?? Date.now();
    let changed = false;

    for (const entry of Object.values(this.state.signals)) {
      if (entry.context.symbol !== symbol) continue;
      if (isTerminalPhase(entry.snapshot.phase)) continue;

      const machine = this.getOrCreateMachine(entry);
      const minStartTs = Math.max(entry.lastProcessed1mTimestamp, entry.registeredAtMs - 60_000);
      const new1m = candles1m
        .filter(
          c =>
            c.timestamp > entry.lastProcessed1mTimestamp &&
            c.timestamp >= minStartTs &&
            c.timestamp + 60_000 <= nowMs
        )
        .sort((a, b) => a.timestamp - b.timestamp);

      for (const c of new1m) {
        const before = machine.getSnapshot();
        machine.processCandle(c);
        const after = machine.getSnapshot();

        entry.lastProcessed1mTimestamp = Math.max(entry.lastProcessed1mTimestamp, c.timestamp);
        entry.candles1m.push(stripCandle(c));
        if (entry.candles1m.length > MAX_ACTIVE_CANDLES_1M) {
          entry.candles1m = entry.candles1m.slice(-MAX_ACTIVE_CANDLES_1M);
        }
        entry.snapshot = after;
        changed = true;

        this.emitTransitionEvents(entry, before, after, c.timestamp);
        if (machine.isTerminal()) {
          this.compactTerminalCandles(entry);
          break;
        }
      }
    }

    if (changed) this.persist();
  }

  /** Returns symbols with active 1M monitoring or open paper positions so live 1M polling stays fed. */
  public getSymbolsNeeding1mFeed(): string[] {
    const symbols = new Set<string>();
    for (const entry of Object.values(this.state.signals)) {
      const p = entry.snapshot.phase;
      if (p === 'MONITORING_1M_CHOCH' || p === 'FIB_50_LIMIT_ARMED' || p === 'OPEN') {
        symbols.add(entry.context.symbol);
      }
    }
    return Array.from(symbols);
  }

  public getSignal(signalId: string): UserShadowTrackedSignal | undefined {
    return this.state.signals[signalId];
  }

  public getPortfolioReport(): UserShadowPortfolioReport {
    let activeWatches = 0;
    let openPositions = 0;
    let winsCount = 0;
    let lossesCount = 0;
    let cancelledBelow2RCount = 0;
    let expiredCount = 0;
    let invalidatedCount = 0;
    let netRealizedR = 0;
    let netRealizedPnlUsd = 0;

    const allEntries = Object.values(this.state.signals);
    for (const entry of allEntries) {
      const snap = entry.snapshot;
      if (
        snap.phase === 'ARMED_WAITING_TOUCH' ||
        snap.phase === 'MONITORING_1M_CHOCH' ||
        snap.phase === 'FIB_50_LIMIT_ARMED'
      ) {
        activeWatches += 1;
      } else if (snap.phase === 'OPEN') {
        openPositions += 1;
      } else if (snap.phase === 'CLOSED') {
        netRealizedR += snap.realizedR;
        netRealizedPnlUsd += snap.realizedPnlUsd;
        if (snap.outcome === 'TP1_BE' || snap.outcome === 'TP2_TRAILED') {
          winsCount += 1;
        } else if (snap.outcome === 'SL') {
          lossesCount += 1;
        }
      } else if (snap.phase === 'CANCELLED_RR_BELOW_2R') {
        cancelledBelow2RCount += 1;
      } else if (snap.phase === 'EXPIRED') {
        expiredCount += 1;
      } else if (snap.phase === 'INVALIDATED') {
        invalidatedCount += 1;
      }
    }

    const closedTrades = winsCount + lossesCount;
    const winRatePct = closedTrades > 0 ? Number(((winsCount / closedTrades) * 100).toFixed(2)) : 0;
    const roundedNetR = Number(netRealizedR.toFixed(2));
    const roundedNetPnl = Number(netRealizedPnlUsd.toFixed(2));
    const currentBalanceUsd = Number((this.config.initialCapitalUsd + roundedNetPnl).toFixed(2));

    return {
      version: 1,
      updatedAt: new Date().toISOString(),
      accountConfig: this.config,
      summary: {
        currentBalanceUsd,
        netRealizedR: roundedNetR,
        netRealizedPnlUsd: roundedNetPnl,
        totalSignals: allEntries.length,
        activeWatches,
        openPositions,
        closedTrades,
        winsCount,
        lossesCount,
        cancelledBelow2RCount,
        expiredCount,
        invalidatedCount,
        winRatePct,
      },
      signals: this.state.signals,
    };
  }

  private getOrCreateMachine(entry: UserShadowTrackedSignal): UserShadowStateMachine {
    const existing = this.machines.get(entry.context.signalId);
    if (existing) return existing;

    const machine = this.replayEntryToMachine(entry);
    this.machines.set(entry.context.signalId, machine);
    return machine;
  }

  private rebuildActiveMachines(): void {
    for (const entry of Object.values(this.state.signals)) {
      if (!isTerminalPhase(entry.snapshot.phase)) {
        const machine = this.replayEntryToMachine(entry);
        this.machines.set(entry.context.signalId, machine);
        entry.snapshot = machine.getSnapshot();
      }
    }
  }

  private replayEntryToMachine(entry: UserShadowTrackedSignal): UserShadowStateMachine {
    const machine = new UserShadowStateMachine(entry.context, this.config);

    type ReplayItem =
      | { kind: '15m'; closeAt: number; candle: Candle }
      | { kind: '1m'; closeAt: number; candle: Candle };

    const timeline: ReplayItem[] = [];
    for (const c15 of entry.candles15m) {
      timeline.push({ kind: '15m', closeAt: c15.timestamp + 15 * 60_000, candle: c15 });
    }
    for (const c1 of entry.candles1m) {
      timeline.push({ kind: '1m', closeAt: c1.timestamp + 60_000, candle: c1 });
    }

    timeline.sort((a, b) => {
      if (a.closeAt !== b.closeAt) return a.closeAt - b.closeAt;
      // 1m bar finishes slightly before or right alongside 15m bar close
      return a.kind === '1m' ? -1 : 1;
    });

    for (const item of timeline) {
      if (machine.isTerminal()) break;
      if (item.kind === '15m') {
        machine.notify15mCandle(item.candle);
      } else {
        machine.processCandle(item.candle);
      }
    }

    return machine;
  }

  private emitTransitionEvents(
    entry: UserShadowTrackedSignal,
    before: UserShadowSnapshot,
    after: UserShadowSnapshot,
    candleTimestamp: number
  ): void {
    const id = entry.context.signalId;
    const sym = entry.context.symbol;

    if (!before.boxBreached15m && after.boxBreached15m) {
      this.appendLedgerEvent('BOX_BREACHED_15M_SWEEP_MODE', id, sym, {
        candleTimestamp,
        requiredChochCount: after.requiredChochCount,
      });
    }

    if (before.phase !== after.phase) {
      this.appendLedgerEvent(`PHASE_${after.phase}`, id, sym, {
        candleTimestamp,
        fromPhase: before.phase,
        toPhase: after.phase,
        fibAnchor: after.fibAnchor,
        fib50EntryPrice: after.fib50EntryPrice,
        stopLoss: after.stopLoss,
        entryPrice: after.entryPrice,
        targetR: after.targetR,
        outcome: after.outcome,
        realizedR: after.realizedR,
        realizedPnlUsd: after.realizedPnlUsd,
        reason: after.terminationReason,
      });
    }

    if (!before.tp1Taken && after.tp1Taken) {
      this.appendLedgerEvent('TP1_50PCT_AND_BE_ARMED', id, sym, {
        candleTimestamp,
        tp1Price: after.tp1Price,
        entryPrice: after.entryPrice,
      });
    }

    if (!before.tp2Taken && after.tp2Taken) {
      this.appendLedgerEvent('TP2_LIQUIDITY_AND_TRAILING_ARMED', id, sym, {
        candleTimestamp,
        tp2Price: after.tp2Price,
        trailingStopPrice: after.trailingStopPrice,
      });
    }
  }

  private compactTerminalCandles(entry: UserShadowTrackedSignal): void {
    entry.candles1m = [];
    entry.candles15m = [];
    this.machines.delete(entry.context.signalId);
  }

  private loadState(): PersistedPortfolioState {
    if (!this.statePath || !fs.existsSync(this.statePath)) {
      return { version: 1, accountConfig: this.config, signals: {} };
    }
    try {
      const raw = fs.readFileSync(this.statePath, 'utf8').replace(/^\uFEFF/, '');
      const parsed = JSON.parse(raw) as Partial<PersistedPortfolioState>;
      if (parsed && typeof parsed === 'object' && parsed.signals) {
        return {
          version: 1,
          accountConfig: this.config,
          signals: parsed.signals,
        };
      }
    } catch (err) {
      console.warn('[UserShadowPortfolioTracker] Failed to load state; starting clean:', err);
    }
    return { version: 1, accountConfig: this.config, signals: {} };
  }

  private persist(): void {
    if (!this.statePath) return;
    try {
      atomicWriteFileSync(this.statePath, JSON.stringify(this.state, null, 2), 'utf8');
    } catch (err) {
      console.warn('[UserShadowPortfolioTracker] Persist failed:', err);
    }
  }

  private appendLedgerEvent(
    eventType: string,
    signalId: string,
    symbol: string,
    payload: Record<string, unknown>
  ): void {
    if (!this.ledgerPath) return;
    try {
      fs.mkdirSync(path.dirname(this.ledgerPath), { recursive: true });
      fs.appendFileSync(
        this.ledgerPath,
        JSON.stringify({
          timestamp: new Date().toISOString(),
          executionMode: this.config.executionMode,
          realBrokerExecutionAllowed: this.config.realBrokerExecutionAllowed,
          eventType,
          signalId,
          symbol,
          ...payload,
        }) + '\n',
        'utf8'
      );
    } catch (err) {
      console.warn('[UserShadowPortfolioTracker] Ledger append failed:', err);
    }
  }
}

function resolveTargetLiquidityPrice(
  candidate: NotificationCandidate,
  zone: { low: number; high: number },
  pipSize: number
): number {
  const isLong = candidate.tradeDirection === 'long';
  const nominalEntry = (zone.low + zone.high) / 2;
  const buffer = 1.5 * pipSize;
  const nominalStop = isLong ? zone.low - buffer : zone.high + buffer;
  const nominalRisk = Math.max(pipSize, Math.abs(nominalEntry - nominalStop));

  // 1. Liquidity Magnet if active, on reward side, and >= 2.0R from nominal entry
  const magnet = candidate.liquidityMagnet;
  if (magnet && magnet.isActive && Number.isFinite(magnet.priceLevel)) {
    const reward = isLong
      ? magnet.priceLevel - nominalEntry
      : nominalEntry - magnet.priceLevel;
    if (reward >= nominalRisk * 2.0) {
      return magnet.priceLevel;
    }
  }

  // 2. Planned TP2 target from TradeExpectancyPlan if valid and >= 2.0R
  const planTp2 = candidate.expectancyPlan?.tp2?.price;
  if (planTp2 !== undefined && Number.isFinite(planTp2)) {
    const reward = isLong ? planTp2 - nominalEntry : nominalEntry - planTp2;
    if (reward >= nominalRisk * 2.0) {
      return planTp2;
    }
  }

  // 3. Paper target selector fallback (strictly >= 2.0R)
  return selectPaperTarget({
    entryPrice: nominalEntry,
    stopLossPrice: nominalStop,
    tradeDirection: candidate.tradeDirection,
    symbol: candidate.symbol,
    liquidityMagnet: candidate.liquidityMagnet,
    opposingObstacle: candidate.opposingObstacle,
  }).targetPrice;
}

function stripCandle(c: Candle): Candle {
  return {
    timestamp: c.timestamp,
    open: c.open,
    high: c.high,
    low: c.low,
    close: c.close,
  };
}

function isTerminalPhase(phase: UserShadowPhase): boolean {
  return (
    phase === 'CLOSED' ||
    phase === 'CANCELLED_RR_BELOW_2R' ||
    phase === 'INVALIDATED' ||
    phase === 'EXPIRED'
  );
}
