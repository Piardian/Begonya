import * as fs from 'fs';
import * as path from 'path';
import { atomicWriteFileSync, readFileWithRetrySync } from './atomicFile';

export class NotifiedStore {
  private dataDir: string;
  private pending = new Set<string>();
  private symbolCooldowns = new Map<string, number>();

  constructor(dataDir = 'data') {
    this.dataDir = dataDir;
  }

  recordSymbolNotification(symbol: string, timestamp: number = Date.now()): void {
    const s = symbol.toUpperCase();
    this.symbolCooldowns.set(s, timestamp);
    this.markAsNotified(`COOLDOWN:${s}:${timestamp}`);
  }

  isSymbolInCooldown(symbol: string, currentMarketTimeMs: number = Date.now(), cooldownMs?: number): boolean {
    if (process.env.ENABLE_SYMBOL_COOLDOWN === 'false') return false;
    const s = symbol.toUpperCase();
    const configuredHours = Number(process.env.SYMBOL_COOLDOWN_HOURS ?? '3');
    const effectiveCooldownMs = cooldownMs ?? ((Number.isFinite(configuredHours) ? configuredHours : 3) * 3600 * 1000);

    let lastTime = this.symbolCooldowns.get(s);
    if (lastTime === undefined) {
      const prefix = `COOLDOWN:${s}:`;
      const keys = this.readKeys();
      for (const k of keys) {
        if (k.startsWith(prefix)) {
          const ts = Number(k.slice(prefix.length));
          if (Number.isFinite(ts) && (lastTime === undefined || ts > lastTime)) {
            lastTime = ts;
          }
        }
      }
      if (lastTime !== undefined) {
        this.symbolCooldowns.set(s, lastTime);
      }
    }

    if (lastTime !== undefined && (currentMarketTimeMs - lastTime) < effectiveCooldownMs && (currentMarketTimeMs >= lastTime)) {
      return true;
    }
    return false;
  }

  private getFilePath(): string {
    return path.join(this.dataDir, 'notified_pois.json');
  }

  private readKeys(): string[] {
    const filePath = this.getFilePath();
    if (!fs.existsSync(filePath)) return [];
    try {
      const content = readFileWithRetrySync(filePath, 'utf8');
      const parsed = JSON.parse(content);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }

  hasBeenNotified(uniqueKey: string): boolean {
    if (this.pending.has(uniqueKey) || this.pending.has(`INVALIDATED:${uniqueKey}`)) return true;
    return this.hasDurablyBeenNotified(uniqueKey);
  }

  /**
   * Prevents "peeling the onion" (falling back to older structural breaks) and backup FVG spam
   * from the same structural break once an impulse has been notified.
   */
  hasImpulseOrNewerBeenNotified(symbol: string, breakTimestamp: number, tradeDirection?: 'long' | 'short'): boolean {
    if (!Number.isFinite(breakTimestamp)) return false;
    const prefix = `${symbol}_15m_`;
    const impulsePrefix = tradeDirection ? `IMPULSE:${symbol}:${tradeDirection}:` : `IMPULSE:${symbol}:`;
    const matchesImpulseOrNewer = (key: string): boolean => {
      if (key.startsWith('INVALIDATED:')) return false;
      if (key.startsWith(impulsePrefix)) {
        const parts = key.split(':');
        const ts = Number(parts[parts.length - 1]);
        return Number.isFinite(ts) && ts >= breakTimestamp;
      }
      if (!key.startsWith(prefix)) return false;
      const parts = key.split('_');
      if (parts.length < 5) return false;
      const notifiedBreakTs = Number(parts[4]);
      return Number.isFinite(notifiedBreakTs) && notifiedBreakTs >= breakTimestamp;
    };

    for (const key of this.pending) {
      if (matchesImpulseOrNewer(key)) return true;
    }

    const keys = this.readKeys();
    return keys.some(matchesImpulseOrNewer);
  }

  hasDurablyBeenNotified(uniqueKey: string): boolean {
    const keys = this.readKeys();
    return keys.includes(uniqueKey) || keys.includes(`INVALIDATED:${uniqueKey}`);
  }

  markPending(uniqueKey: string): void { this.pending.add(uniqueKey); }
  clearPending(uniqueKey: string): void { this.pending.delete(uniqueKey); }

  reservePending(keys: readonly string[]): boolean {
    const uniqueKeys = [...new Set(keys.filter(Boolean))];
    if (uniqueKeys.some(key => this.hasBeenNotified(key))) return false;
    for (const key of uniqueKeys) this.pending.add(key);
    return true;
  }

  /**
   * Marks a zone as permanently invalidated (e.g. completed candle closed beyond invalidation side)
   * without marking its parent structural break as notified (so deeper unmitigated POIs from the same break remain valid).
   */
  markAsInvalidated(uniqueKey: string): void {
    this.pending.delete(uniqueKey);
    if (uniqueKey.startsWith('POI:') || uniqueKey.startsWith('INVALIDATED:')) {
      this.markAsNotified(uniqueKey);
      return;
    }
    this.markAsNotified(`INVALIDATED:${uniqueKey}`);
  }

  markAsNotified(uniqueKey: string): void {
    this.pending.delete(uniqueKey);
    if (!fs.existsSync(this.dataDir)) {
      fs.mkdirSync(this.dataDir, { recursive: true });
    }

    const filePath = this.getFilePath();
    let keys: string[] = [];

    if (fs.existsSync(filePath)) {
      try {
        const content = readFileWithRetrySync(filePath, 'utf8');
        keys = JSON.parse(content);
      } catch (e) {
        keys = [];
      }
    }

    if (!keys.includes(uniqueKey)) {
      keys.push(uniqueKey);
    }

    // Limit to 1000 keys (prune oldest 500)
    if (keys.length > 1000) {
      keys = keys.slice(keys.length - 500);
    }

    atomicWriteFileSync(filePath, JSON.stringify(keys, null, 2), 'utf8');
  }
}
