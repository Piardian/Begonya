import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { atomicWriteFileSync, readFileWithRetrySync } from '../server/atomicFile';

describe('atomicFile utilities', () => {
  let tmpDir: string;

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'atomic-file-test-'));
  });

  afterEach(() => {
    jest.restoreAllMocks();
    if (fs.existsSync(tmpDir)) {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  test('writes target atomically without leaving leftover .tmp files', () => {
    const target = path.join(tmpDir, 'nested', 'state.json');
    atomicWriteFileSync(target, '{"ok":true}', 'utf8');

    expect(readFileWithRetrySync(target, 'utf8')).toBe('{"ok":true}');
    const leftovers = fs.readdirSync(path.dirname(target)).filter(name => name.endsWith('.tmp'));
    expect(leftovers).toEqual([]);
  });

  test('retries transient EBUSY rename failures and cleans up temp files on fatal errors', () => {
    const fsRuntime = require('fs') as typeof fs;
    const target = path.join(tmpDir, 'retry.json');
    const origRename = fsRuntime.renameSync.bind(fsRuntime);
    let calls = 0;
    jest.spyOn(fsRuntime, 'renameSync').mockImplementation((src, dest) => {
      calls += 1;
      if (calls < 3) {
        const err = new Error('EBUSY') as NodeJS.ErrnoException;
        err.code = 'EBUSY';
        throw err;
      }
      return origRename(src, dest);
    });

    atomicWriteFileSync(target, 'recovered', 'utf8');
    expect(calls).toBe(3);
    expect(fs.readFileSync(target, 'utf8')).toBe('recovered');
    expect(fs.readdirSync(tmpDir).filter(name => name.endsWith('.tmp'))).toEqual([]);

    jest.restoreAllMocks();
    const failingTarget = path.join(tmpDir, 'fail.json');
    jest.spyOn(fsRuntime, 'renameSync').mockImplementation(() => {
      const err = new Error('EIO') as NodeJS.ErrnoException;
      err.code = 'EIO';
      throw err;
    });

    expect(() => atomicWriteFileSync(failingTarget, 'fail', 'utf8')).toThrow('EIO');
    expect(fs.readdirSync(tmpDir).filter(name => name.endsWith('.tmp'))).toEqual([]);
  });
});
