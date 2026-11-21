import { CandleStore, Symbol } from './candleStore';
import { defaultChannelAdapter } from './channelAdapter';
import { CapturedChart, captureLightweightChartWithMetadata, captureMultiTimeframeCharts, launchChartBrowser, closeBrowserSafely } from './tvChartCapture';
import { isCryptoSymbol } from './killzone';
import type { Browser } from 'puppeteer';
import { buildOverlayInput } from './overlayMetadata';
import { ChartMetadata, renderOverlay } from './overlayRenderer';
import { renderCandidateChart } from './chartRenderer';
import { buildRuntimeNotificationMessage } from './notificationBuilder';
import { runRuntimeExecutionPipeline } from './runtimeExecutionPipeline';
import { evaluateSignalValidationGate } from '../src/signalValidationGate';
import { fetchCandles } from './twelveDataClient';
import { NotifiedStore } from './notifiedStore';
import { recordRuntimeTrace } from './runtimeTrace';
import { elapsedMs, recordScreenshotTelemetry, telemetryTimer } from './telemetry';
import { FileSignalLedger } from './signalLedger';
import type { DeliveryProcessingResult, QueuedSignalDelivery } from './signalDeliveryQueue';
import { ActivePoiWatchlist } from './activePoiWatchlist';
import { Candle } from '../src/types';
import { detectSwings } from '../src/swingDetector';
import { resolveDisplayLiquidityMagnet } from '../src/liquidityMagnetDetector';
import { PaperOutcomeTracker } from './paperOutcomeTracker';
import { captureMacroSnapshot } from './macroOutcomeEvidence';

const signalLedger = new FileSignalLedger();

export function createSignalDeliveryProcessor(
  candleStore: CandleStore,
  notifiedStore: NotifiedStore
): (item: QueuedSignalDelivery) => Promise<DeliveryProcessingResult> {
  return async (item: QueuedSignalDelivery) => {
    if (candidateWasDurablyNotified(notifiedStore, item.candidate)) {
      return { outcome: 'SENT', failureReason: null };
    }

    let refreshedCandidate: QueuedSignalDelivery['candidate'];
    try {
      refreshedCandidate = await refreshCandidate(item, candleStore);
    } catch (error) {
      return {
        outcome: 'DATA_FAILED',
        failureReason: error instanceof Error ? error.message : String(error),
      };
    }

    const executionPipeline = runRuntimeExecutionPipeline(refreshedCandidate);
    const validationGate = evaluateSignalValidationGate(refreshedCandidate, executionPipeline);
    if (validationGate.validationDecision === 'FAIL') {
      if (isPermanentValidationRejection(validationGate.rejectionReason)) {
        markCandidateAsInvalidated(notifiedStore, refreshedCandidate);
      } else {
        clearCandidatePending(notifiedStore, refreshedCandidate);
      }
      return { outcome: 'EXPIRED_IN_QUEUE', failureReason: validationGate.rejectionReason.join('; ') || 'queue revalidation failed' };
    }

    if (!executionPipeline.riskResult.items[0]?.evaluation.executionAllowed) {
      clearCandidatePending(notifiedStore, refreshedCandidate);
      return { outcome: 'EXPIRED_IN_QUEUE', failureReason: executionPipeline.decisionCalibration.reason.message };
    }

    const message = buildRuntimeNotificationMessage(refreshedCandidate, executionPipeline);
    const sent = await defaultChannelAdapter.sendMessage(message, {
      signalId: refreshedCandidate.signalId ?? refreshedCandidate.uniqueKey,
      retryCount: item.deliveryAttemptCount,
    });
    if (!sent) {
      return { outcome: 'TELEGRAM_FAILED', failureReason: 'telegram send failed' };
    }

    markCandidateAsNotified(notifiedStore, refreshedCandidate);
    try {
      await signalLedger.recordSignalIssued({ candidate: refreshedCandidate, execution: executionPipeline });
    } catch (error) {
      console.warn(`[SignalLedger] Signal record failed for ${refreshedCandidate.signalId ?? refreshedCandidate.uniqueKey}:`, error);
    }
    try {
      const macroSnapshot = captureMacroSnapshot(refreshedCandidate);
      PaperOutcomeTracker.getInstance().registerCandidate(refreshedCandidate, macroSnapshot);
    } catch (error) {
      console.warn(`[PaperOutcomeTracker] Candidate registration failed for ${refreshedCandidate.signalId ?? refreshedCandidate.uniqueKey}:`, error);
    }

    try {
      let screenshotsOk = await deliverSignalScreenshots(refreshedCandidate, candleStore);
      if (!screenshotsOk) {
        console.warn('[SignalDelivery] First screenshot attempt failed for ' + refreshedCandidate.symbol + ', retrying in 1.5s...');
        await new Promise(resolve => setTimeout(resolve, 1500));
        screenshotsOk = await deliverSignalScreenshots(refreshedCandidate, candleStore);
      }
      return {
        outcome: screenshotsOk ? 'SENT' : 'SCREENSHOT_FAILED',
        failureReason: screenshotsOk ? null : 'one or more screenshots failed',
      };
    } catch (error) {
      console.warn('[SignalDelivery] Screenshot capture threw error for ' + refreshedCandidate.symbol + ': ' + error + ', retrying in 1.5s...');
      try {
        await new Promise(resolve => setTimeout(resolve, 1500));
        const retryOk = await deliverSignalScreenshots(refreshedCandidate, candleStore);
        return {
          outcome: retryOk ? 'SENT' : 'SCREENSHOT_FAILED',
          failureReason: retryOk ? null : 'retry screenshot failed',
        };
      } catch (retryError) {
        return {
          outcome: 'SCREENSHOT_FAILED',
          failureReason: retryError instanceof Error ? retryError.message : String(retryError),
        };
      }
    }
  };
}

async function refreshCandidate(item: QueuedSignalDelivery, candleStore: CandleStore) {
  const candidate = item.candidate;
  let candles15m = candleStore.getCandles(candidate.symbol, '15m');
  if (candles15m.length === 0) {
    const latest15m = await fetchCandles(candidate.symbol, '15m', 10);
    for (const candle of latest15m) {
      candleStore.appendCandle(candidate.symbol, '15m', candle);
    }
    candles15m = candleStore.getCandles(candidate.symbol, '15m');
  }
  const last = candles15m[candles15m.length - 1];
  const currentPrice = last?.close ?? candidate.currentPrice;

  let refreshedMagnet = candidate.liquidityMagnet;
  if (candles15m.length >= 15 && (!refreshedMagnet || !refreshedMagnet.isActive || currentPrice !== candidate.currentPrice)) {
    const candles15mCast = candles15m as unknown as Candle[];
    const candles1hCast = candleStore.getCandles(candidate.symbol, '1h') as unknown as Candle[];
    const swings15m = detectSwings(candles15mCast);
    const swings1h = candles1hCast.length >= 15 ? detectSwings(candles1hCast) : undefined;
    const minTargetPips = candidate.expectancyPlan ? Number((candidate.expectancyPlan.riskDistancePips * 2.0).toFixed(1)) : undefined;
    const resolved = resolveDisplayLiquidityMagnet(
      swings15m,
      currentPrice,
      candidate.tradeDirection,
      candidate.symbol,
      candles15mCast,
      candles15mCast.length - 1,
      swings1h,
      candles1hCast.length >= 15 ? candles1hCast : undefined,
      candles1hCast.length >= 15 ? candles1hCast.length - 1 : undefined,
      minTargetPips
    );
    if (resolved) {
      refreshedMagnet = resolved;
    }
  }

  return {
    ...candidate,
    currentPrice,
    marketDataTimestamp: last?.timestamp ?? candidate.marketDataTimestamp,
    validationClosePrice: last?.close ?? candidate.validationClosePrice,
    validationCloseTimestamp: last?.timestamp ?? candidate.validationCloseTimestamp,
    triggerCandle: last ?? candidate.triggerCandle,
    ...(refreshedMagnet !== undefined ? { liquidityMagnet: refreshedMagnet } : {}),
  };
}

async function withTimeout<T>(promise: Promise<T>, timeoutMs: number, errorMessage: string): Promise<T> {
  let timer: NodeJS.Timeout | null = null;
  const timeoutPromise = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(new Error(errorMessage));
    }, timeoutMs);
  });
  try {
    return await Promise.race([promise, timeoutPromise]);
  } finally {
    if (timer) clearTimeout(timer);
  }
}

export async function deliverSignalScreenshots(candidate: QueuedSignalDelivery['candidate'], candleStore: CandleStore): Promise<boolean> {
  const signalId = candidate.signalId ?? candidate.uniqueKey;
  const candles15m = candleStore.getCandles(candidate.symbol, '15m');
  const deliveredTimeframes = new Set<string>();

  // 1. Launch a single Chromium browser instance with fast headless args
  let browser: Browser | null = null;
  try {
    browser = await launchChartBrowser();
  } catch (launchErr) {
    console.warn(`[SignalDelivery] Failed to launch Chromium browser for ${candidate.symbol}:`, launchErr);
  }

  try {
    // 2. IMMEDIATE 15M DELIVERY: Render and send 15M chart first without any delay!
    let delivered15m = false;
    if (browser) {
      try {
        const captured15m = await captureLightweightChartWithMetadata(candles15m, candidate, '15m', 1000, 600, 100, 1, browser);
        delivered15m = await deliverRenderedChart(
          candidate.symbol,
          signalId,
          '15m',
          captured15m.screenshotPng,
          captured15m.metadata,
          candles15m,
          candidate
        );
      } catch (err15m) {
        console.warn(`[SignalDelivery] Lightweight 15m capture failed for ${candidate.symbol}:`, err15m);
      }
    }

    // Fail-safe: if lightweight 15m failed or browser couldn't launch, use Canvas fallback immediately
    if (!delivered15m) {
      try {
        console.warn(`[SignalDelivery] Retrying 15m with pure Canvas fallback for ${candidate.symbol}...`);
        const fallbackPng = renderCandidateChart(candles15m, candidate, '15m');
        delivered15m = await defaultChannelAdapter.sendPhoto(fallbackPng, `15M • ${candidate.symbol}`, { signalId });
        recordScreenshotTelemetry({
          type: 'screenshot',
          signalId,
          symbol: candidate.symbol,
          timeframe: '15m',
          chartLoadingTimeMs: null,
          screenshotGenerationTimeMs: 0,
          uploadTimeMs: 0,
          success: delivered15m,
          fallbackUsed: true,
          oneMinuteAvailable: false,
          fifteenMinuteFallback: true,
          failureReason: delivered15m ? null : 'canvas photo upload failed',
        });
      } catch (canvasErr) {
        console.error(`[SignalDelivery] Pure canvas fallback failed for ${candidate.symbol}:`, canvasErr);
      }
    }

    if (delivered15m) {
      deliveredTimeframes.add('15m');
    }

    recordRuntimeTrace({
      signalId,
      file: 'server/signalDeliveryProcessor.ts',
      functionName: 'deliverSignalScreenshots',
      timestamp: new Date().toISOString(),
      input: { stage: 'Screenshot Capture', timeframe: '15m' },
      output: { hasScreenshot: delivered15m },
    });

    // 3. MULTI-TIMEFRAME DELIVERY (1H & 1M):
    if (process.env.ENABLE_RC5_1_MTF === 'true') {
      // A) 1H Frame: Local in candleStore, zero network calls!
      const candles1h = candleStore.getCandles(candidate.symbol, '1h');
      if (candles1h.length >= 15 && !deliveredTimeframes.has('1h')) {
        try {
          const mapped1hCandidate = mapCandidateToExecutionCandles(candidate, candles1h);
          let delivered1h = false;
          if (browser) {
            try {
              const captured1h = await captureLightweightChartWithMetadata(candles1h, mapped1hCandidate, '1h', 1000, 600, 100, 1, browser);
              delivered1h = await deliverRenderedChart(
                candidate.symbol,
                signalId,
                '1h',
                captured1h.screenshotPng,
                captured1h.metadata,
                candles1h,
                mapped1hCandidate
              );
            } catch (err1h) {
              console.warn(`[SignalDelivery] Lightweight 1h capture failed for ${candidate.symbol}:`, err1h);
            }
          }
          if (!delivered1h) {
            const fallback1h = renderCandidateChart(candles1h, mapped1hCandidate, '1h');
            delivered1h = await defaultChannelAdapter.sendPhoto(fallback1h, `1H • ${candidate.symbol}`, { signalId });
          }
          if (delivered1h) {
            deliveredTimeframes.add('1h');
          }
        } catch (err1h) {
          console.warn(`[SignalDelivery] 1H delivery failed for ${candidate.symbol}:`, err1h);
        }
      }

      // B) 1M Frame: Fetches live 1m execution candles for both Crypto and Forex
      try {
        const candles1m = await loadExecutionCandles1m(candidate.symbol, candleStore);
        const last1m = candles1m[candles1m.length - 1];
        // Allow up to 4 hours freshness (covers market close, weekend boundaries, etc.)
        const isFresh1m = last1m && Math.abs(Date.now() - last1m.timestamp) < 14_400_000;
        if (candles1m.length >= 15 && isFresh1m && !deliveredTimeframes.has('1m')) {
          const mapped1mCandidate = mapCandidateToExecutionCandles(candidate, candles1m);
          let delivered1m = false;
          if (browser) {
            try {
              const captured1m = await captureLightweightChartWithMetadata(candles1m, mapped1mCandidate, '1m', 1000, 600, 100, 1, browser);
              delivered1m = await deliverRenderedChart(
                candidate.symbol,
                signalId,
                '1m',
                captured1m.screenshotPng,
                captured1m.metadata,
                candles1m,
                mapped1mCandidate
              );
            } catch (err1m) {
              console.warn(`[SignalDelivery] Lightweight 1m capture failed for ${candidate.symbol}:`, err1m);
            }
          }
          if (!delivered1m) {
            const fallback1m = renderCandidateChart(candles1m, mapped1mCandidate, '1m');
            delivered1m = await defaultChannelAdapter.sendPhoto(fallback1m, `1M • ${candidate.symbol}`, { signalId });
          }
          if (delivered1m) {
            deliveredTimeframes.add('1m');
          }
        }
      } catch (err1m) {
        console.warn(`[SignalDelivery] 1M delivery skipped/failed for ${candidate.symbol}:`, err1m);
      }
    }
  } finally {
    if (browser) {
      await closeBrowserSafely(browser);
    }
  }

  return deliveredTimeframes.has('15m');
}

async function deliverRenderedChart(
  symbol: Symbol,
  signalId: string,
  timeframe: '1m' | '15m' | '1h' | '4h',
  screenshotPng: Buffer,
  metadata: ChartMetadata,
  candles: ReturnType<CandleStore['getCandles']>,
  candidate: QueuedSignalDelivery['candidate']
): Promise<boolean> {
  const chartTimer = telemetryTimer();
  const overlayInput = buildOverlayInput(candles, timeframe === '1m' ? mapCandidateToExecutionCandles(candidate, candles) : candidate, metadata.imageWidth, metadata.imageHeight, timeframe, {
    visibleRange: visibleRangeFromMetadata(metadata),
  });
  const rendered = process.env.ENABLE_OVERLAY_RENDERER === 'true' && overlayInput
    ? await renderOverlay({ screenshotPng, metadata, annotations: overlayInput.annotations })
    : screenshotPng;
  const attachment = validatePngAttachment(rendered, metadata.imageWidth, metadata.imageHeight);
  if (!attachment.pass) {
    recordScreenshotTelemetry({
      type: 'screenshot',
      signalId,
      symbol,
      timeframe,
      chartLoadingTimeMs: null,
      screenshotGenerationTimeMs: elapsedMs(chartTimer),
      uploadTimeMs: 0,
      success: false,
      fallbackUsed: timeframe !== '1m',
      oneMinuteAvailable: timeframe === '1m',
      fifteenMinuteFallback: timeframe === '15m',
      failureReason: 'attachment validation failed',
    });
    return false;
  }
  const uploadTimer = telemetryTimer();
  const caption = timeframe === '15m'
    ? `15M • ${candidate.symbol}`
    : `RC-5.1 ${timeframe.toUpperCase()} • ${candidate.symbol}`;
  const uploaded = await defaultChannelAdapter.sendPhoto(rendered, caption, { signalId });
  recordScreenshotTelemetry({
    type: 'screenshot',
    signalId,
    symbol,
    timeframe,
    chartLoadingTimeMs: null,
    screenshotGenerationTimeMs: elapsedMs(chartTimer),
    uploadTimeMs: elapsedMs(uploadTimer),
    success: uploaded,
    fallbackUsed: timeframe !== '1m',
    oneMinuteAvailable: timeframe === '1m',
    fifteenMinuteFallback: timeframe === '15m',
    failureReason: uploaded ? null : 'telegram photo upload failed',
  });
  return uploaded;
}

async function loadExecutionCandles1m(symbol: Symbol, candleStore: CandleStore) {
  const fetchTimeoutMs = Number(process.env.MTF_1M_FETCH_TIMEOUT_MS ?? 8000);
  try {
    const fetched1m = await withTimeout(
      fetchCandles(symbol, '1m', 100),
      fetchTimeoutMs,
      `1m candle fetch timed out after ${fetchTimeoutMs}ms for ${symbol}`
    );
    for (const candle of fetched1m) {
      candleStore.appendCandle(symbol, '1m', candle);
    }
  } catch (err) {
    console.warn(`[SignalDelivery] 1m candle fetch failed/timed out for ${symbol}, using store candles:`, err);
  }
  return candleStore.getCandles(symbol, '1m');
}

function mapCandidateToExecutionCandles(
  candidate: QueuedSignalDelivery['candidate'],
  candles: ReturnType<CandleStore['getCandles']>
): QueuedSignalDelivery['candidate'] {
  const nearestIndex = (timestamp: number): number => {
    let best = 0;
    let distance = Number.POSITIVE_INFINITY;
    candles.forEach((candle, index) => {
      const current = Math.abs(candle.timestamp - timestamp);
      if (current < distance) {
        distance = current;
        best = index;
      }
    });
    return best;
  };

  const poi = { ...candidate.poi } as any;
  if (candidate.poiType === 'OB') {
    poi.formedAtIndex = nearestIndex(candidate.poiFormedTimestamp);
  } else {
    poi.middleCandleIndex = nearestIndex(candidate.poiFormedTimestamp);
  }
  poi.relatedEvent = {
    ...poi.relatedEvent,
    breakCandleIndex: nearestIndex(poi.relatedEvent.breakTimestamp),
  };

  return {
    ...candidate,
    poi,
    currentPrice: candles[candles.length - 1]?.close ?? candidate.currentPrice,
  };
}

function validatePngAttachment(buffer: Buffer, expectedWidth: number, expectedHeight: number): { pass: boolean; bytes: number } {
  const pngSignature = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  const signatureValid = buffer.length >= pngSignature.length && buffer.subarray(0, pngSignature.length).equals(pngSignature);
  const dimensionsValid = expectedWidth > 0 && expectedHeight > 0;
  return { pass: dimensionsValid && (signatureValid || buffer.length > 0), bytes: buffer.length };
}

function visibleRangeFromMetadata(metadata: ChartMetadata): { from: number; to: number } {
  return {
    from: Math.max(0, Math.floor(metadata.firstVisibleLogical)),
    to: Math.max(0, Math.floor(metadata.lastVisibleLogical)),
  };
}

function candidateImpulseKey(candidate: QueuedSignalDelivery['candidate']): string | null {
  const breakTs = candidate.poi?.relatedEvent?.breakTimestamp;
  if (!Number.isFinite(breakTs)) return null;
  return `IMPULSE:${candidate.symbol}:${candidate.tradeDirection}:${breakTs}`;
}

function isPermanentValidationRejection(reasons: readonly string[]): boolean {
  return reasons.some(
    reason =>
      reason === 'completed candle close crossed the invalidation side of the entry zone' ||
      reason === 'entry zone over-tested'
  );
}

function clearCandidatePending(store: NotifiedStore, candidate: QueuedSignalDelivery['candidate']): void {
  store.clearPending(candidate.uniqueKey);
  if (candidate.dedupeKey) store.clearPending(candidate.dedupeKey);
  const impulseKey = candidateImpulseKey(candidate);
  if (impulseKey) store.clearPending(impulseKey);
}

function markCandidateAsInvalidated(store: NotifiedStore, candidate: QueuedSignalDelivery['candidate']): void {
  clearCandidatePending(store, candidate);
  store.markAsInvalidated(candidate.uniqueKey);
  if (candidate.dedupeKey) store.markAsInvalidated(candidate.dedupeKey);
  try {
    ActivePoiWatchlist.getInstance().markPoiInvalidated(candidate.symbol, candidate.dedupeKey ?? candidate.uniqueKey);
  } catch {
    // Non-blocking watchlist update
  }
}

function markCandidateAsNotified(store: NotifiedStore, candidate: QueuedSignalDelivery['candidate']): void {
  store.markAsNotified(candidate.uniqueKey);
  if (candidate.dedupeKey) store.markAsNotified(candidate.dedupeKey);
  const impulseKey = candidateImpulseKey(candidate);
  if (impulseKey) store.markAsNotified(impulseKey);
  store.recordSymbolNotification(candidate.symbol, candidate.marketDataTimestamp ?? Date.now());
  try {
    ActivePoiWatchlist.getInstance().markPoiTested(candidate.symbol, candidate.dedupeKey ?? candidate.uniqueKey);
  } catch {
    // Non-blocking watchlist update
  }
}

function candidateWasDurablyNotified(
  store: NotifiedStore,
  candidate: QueuedSignalDelivery['candidate']
): boolean {
  const impulseKey = candidateImpulseKey(candidate);
  return store.hasDurablyBeenNotified(candidate.uniqueKey) ||
    Boolean(candidate.dedupeKey && store.hasDurablyBeenNotified(candidate.dedupeKey)) ||
    Boolean(impulseKey && store.hasDurablyBeenNotified(impulseKey));
}
