import * as fs from 'fs';
import * as path from 'path';

const RETRYABLE_FS_CODES = new Set(['EBUSY', 'EPERM', 'EACCES']);
const BACKOFF_MS = [10, 25, 50, 100];

function syncSleepMs(durationMs: number): void {
  try {
    const sab = new SharedArrayBuffer(4);
    const view = new Int32Array(sab);
    Atomics.wait(view, 0, 0, durationMs);
  } catch {
    const deadline = Date.now() + durationMs;
    while (Date.now() < deadline) {
      // Fallback busy wait if SharedArrayBuffer is unavailable
    }
  }
}

function isRetryableFsError(error: unknown): boolean {
  const code = (error as NodeJS.ErrnoException | undefined)?.code;
  return typeof code === 'string' && RETRYABLE_FS_CODES.has(code);
}

/**
 * Atomically persists content via a unique sibling `.tmp` file with bounded
 * Windows `EBUSY`/`EPERM`/`EACCES` rename retries and guaranteed temp cleanup.
 */
export function atomicWriteFileSync(
  filePath: string,
  content: string | NodeJS.ArrayBufferView,
  encoding: BufferEncoding = 'utf8'
): void {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  const tempFilePath = `${filePath}.${process.pid}.${Date.now()}.${Math.random().toString(36).slice(2, 8)}.tmp`;

  try {
    if (typeof content === 'string') {
      fs.writeFileSync(tempFilePath, content, encoding);
    } else {
      fs.writeFileSync(tempFilePath, content);
    }

    for (let attempt = 0; ; attempt += 1) {
      try {
        fs.renameSync(tempFilePath, filePath);
        return;
      } catch (error) {
        if (!isRetryableFsError(error) || attempt >= BACKOFF_MS.length) {
          throw error;
        }
        syncSleepMs(BACKOFF_MS[attempt]);
      }
    }
  } finally {
    try {
      if (fs.existsSync(tempFilePath)) {
        fs.unlinkSync(tempFilePath);
      }
    } catch {
      // Best-effort cleanup so failed atomic writes do not leave stale .tmp files.
    }
  }
}

/**
 * Reads a text file with short retries on transient Windows file lock errors.
 */
export function readFileWithRetrySync(filePath: string, encoding: BufferEncoding = 'utf8'): string {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return fs.readFileSync(filePath, encoding);
    } catch (error) {
      if (!isRetryableFsError(error) || attempt >= BACKOFF_MS.length) {
        throw error;
      }
      syncSleepMs(BACKOFF_MS[attempt]);
    }
  }
}
