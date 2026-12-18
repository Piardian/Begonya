import express from 'express';
import * as fs from 'fs';
import * as path from 'path';
import * as child_process from 'child_process';
import { getTwelveDataQueueMetrics } from './twelveDataClient';
import { getTelegramHealthSnapshot } from './telegramSender';
import type { SignalDeliveryQueueMetrics } from './signalDeliveryQueue';
import { ActivePoiWatchlist } from './activePoiWatchlist';
import { UserShadowPortfolioTracker } from './userShadowPortfolioTracker';

export const app = express();
app.use(express.json());

export interface RuntimeReadinessState {
  readonly status: 'starting' | 'initializing' | 'ready' | 'degraded';
  readonly startedAt: string;
  readonly httpBoundAt: string | null;
  readonly initialPollingStartedAt: string | null;
  readonly initialPollingCompletedAt: string | null;
  readonly intervalsStartedAt: string | null;
  readonly deliveryQueueStarted: boolean;
  readonly lastError: string | null;
}

let readinessState: RuntimeReadinessState = {
  status: 'starting',
  startedAt: new Date().toISOString(),
  httpBoundAt: null,
  initialPollingStartedAt: null,
  initialPollingCompletedAt: null,
  intervalsStartedAt: null,
  deliveryQueueStarted: false,
  lastError: null,
};

let deliveryQueueMetricsProvider: (() => SignalDeliveryQueueMetrics) | null = null;

export function updateRuntimeReadiness(patch: Partial<RuntimeReadinessState>): void {
  readinessState = Object.freeze({
    ...readinessState,
    ...patch,
  });
}

export function configureDeliveryQueueMetrics(
  provider: (() => SignalDeliveryQueueMetrics) | null
): void {
  deliveryQueueMetricsProvider = provider;
}

export function resetRuntimeReadinessForTests(): void {
  readinessState = {
    status: 'starting',
    startedAt: new Date().toISOString(),
    httpBoundAt: null,
    initialPollingStartedAt: null,
    initialPollingCompletedAt: null,
    intervalsStartedAt: null,
    deliveryQueueStarted: false,
    lastError: null,
  };
  deliveryQueueMetricsProvider = null;
}

app.get('/health', (req, res) => {
  res.status(200).json({ status: 'ok' });
});

app.get('/readiness', (req, res) => {
  const telegram = getTelegramHealthSnapshot();
  const deliveryQueue = deliveryQueueMetricsProvider?.() ?? null;
  const telegramRequired = process.env.REQUIRE_TELEGRAM_READINESS === 'true';
  const queueHeartbeatHealthy = deliveryQueue !== null &&
    deliveryQueue.running &&
    heartbeatIsFresh(deliveryQueue.lastHeartbeatAt);
  const queueHealthy = queueHeartbeatHealthy &&
    deliveryQueue.lastError === null;
  const telegramHealthy = telegram.status === 'ok' || !telegramRequired;
  const ready = readinessState.status === 'ready' &&
    readinessState.deliveryQueueStarted &&
    telegramHealthy &&
    queueHealthy;
  const blockingReasons = [
    readinessState.status !== 'ready' ? `runtime status is ${readinessState.status}` : null,
    !readinessState.deliveryQueueStarted ? 'delivery queue is not started' : null,
    telegramRequired && telegram.status !== 'ok' ? `telegram status is ${telegram.status}` : null,
    !queueHeartbeatHealthy ? 'delivery queue worker heartbeat is not healthy' : null,
    deliveryQueue?.lastError ? `delivery queue error: ${deliveryQueue.lastError}` : null,
  ].filter((reason): reason is string => reason !== null);

  const effectiveStatus = ready
    ? 'ready'
    : readinessState.status === 'starting' || readinessState.status === 'initializing'
      ? readinessState.status
      : 'degraded';

  res.status(ready ? 200 : 503).json({
    ready,
    blockingReasons,
    ...readinessState,
    status: effectiveStatus,
    telegram,
    deliveryQueue,
    provider: {
      name: 'TWELVE_DATA',
      ...getTwelveDataQueueMetrics(),
    },
  });
});

app.get('/delivery/metrics', (req, res) => {
  const deliveryQueue = deliveryQueueMetricsProvider?.() ?? null;
  res.status(deliveryQueue ? 200 : 503).json({ deliveryQueue });
});

app.get('/provider/metrics', (req, res) => {
  res.status(200).json({
    provider: 'TWELVE_DATA',
    ...getTwelveDataQueueMetrics(),
  });
});

app.get('/watchlist', (req, res) => {
  try {
    const watchlist = ActivePoiWatchlist.getInstance();
    const activeSymbols = watchlist.getActiveSymbols();
    const activePois = watchlist.getActivePois();
    res.status(200).json({
      count: activePois.length,
      activeSymbols,
      activePois,
    });
  } catch (error) {
    res.status(500).json({ error: String(error) });
  }
});

app.get('/shadow-portfolio', (req, res) => {
  try {
    const report = UserShadowPortfolioTracker.getInstance().getPortfolioReport();
    res.status(200).json(report);
  } catch (error) {
    res.status(500).json({ error: String(error) });
  }
});

app.get('/shadow/scorecard', (req, res) => {
  try {
    const days = req.query.days ? String(req.query.days) : '30';
    const isTelegram = req.query.telegram === 'true' || req.query.broadcast === 'true';
    const format = req.query.format ? String(req.query.format) : 'json';
    const isAll = days === 'all';
    const candidatePaths = [
      path.resolve(process.cwd(), 'scripts', 'get_scorecard.py'),
      path.resolve(__dirname, '..', '..', 'scripts', 'get_scorecard.py'),
      path.resolve(__dirname, '..', 'scripts', 'get_scorecard.py'),
      path.resolve(process.cwd(), 'smc_engine', 'scripts', 'get_scorecard.py'),
    ];
    const scriptPath = candidatePaths.find(p => fs.existsSync(p)) ?? candidatePaths[0];
    const args = [scriptPath];

    if (format === 'json') {
      args.push('--json');
    }
    if (isAll) {
      args.push('--all');
    } else {
      args.push('--days', days);
    }
    if (isTelegram) {
      args.push('--telegram');
    }

    const result = child_process.spawnSync('python', args, {
      encoding: 'utf-8',
      timeout: 30000,
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    });
    if (result.status !== 0) {
      return res.status(500).json({ error: result.stderr || 'Scorecard execution failed' });
    }

    if (format === 'json') {
      try {
        const data = JSON.parse(result.stdout);
        return res.status(200).json(data);
      } catch {
        return res.status(200).send(result.stdout);
      }
    } else {
      res.type('text/markdown').send(result.stdout);
    }
  } catch (error) {
    res.status(500).json({ error: String(error) });
  }
});

function heartbeatIsFresh(timestamp: string | null): boolean {
  if (!timestamp) return false;
  const heartbeat = Date.parse(timestamp);
  if (!Number.isFinite(heartbeat)) return false;
  const configured = Number(process.env.DELIVERY_QUEUE_HEARTBEAT_MAX_AGE_MS ?? 30_000);
  const maxAgeMs = Number.isFinite(configured) && configured > 0 ? configured : 30_000;
  return Date.now() - heartbeat <= maxAgeMs;
}
