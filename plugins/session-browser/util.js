// Shared helpers for the session-browser Host half.
//
// Two rules this file exists to keep honest:
//   * every value that cannot be established is null, never a guess;
//   * every durable write is atomic (temp file + rename), so a crash can never
//     publish a half-written request, state or discovery file.
import { promises as fs, existsSync } from 'node:fs';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { fileURLToPath } from 'node:url';

export const NS = 'session-browser';
export const PANEL_ID = 'session-browser';
export const PANEL_ORDER = 50;

/** Bridge-facing protocol identity. The Bridge reads it from the discovery file. */
export const PROTOCOL = 'session-browser-bridge';
export const API_VERSION = 'session-bridge/1';
export const PROTOCOL_VERSION = 1;

/** Route on the DSH web server: token-authenticated, for local Bridge processes. */
export const BRIDGE_ROUTE = '/api/session-browser';
/** Route on the shared `/api` channel: browser-session authenticated, for the panel. */
export const PANEL_ROUTE = '/api/session-browser-panel';

/** Heartbeat cadence and the freshness threshold the Conductor side already uses. */
export const HEARTBEAT_SECONDS = 2;
export const STALE_AFTER_SECONDS = 10;
/** Discovery descriptor TTL; refreshed by every heartbeat. */
export const DISCOVERY_TTL_SECONDS = 60;

export const LIMITS = {
  /** One attempt id, matching the mailbox convention of the existing executor. */
  attempt_id: /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/,
  max_prompt_bytes: 1024 * 1024,
  max_state_bytes: 2 * 1024 * 1024,
  /** Bounded attempts kept in the tracker; terminal ones are evicted oldest-first. */
  max_tracked_attempts: 200,
};

export const CAPABILITIES = [
  'sessions.v1',
  'binding.v1',
  'dispatch.v1',
  'attempts.v1',
  'cancel.v1',
  'catalog.v1',
];

const stringOrNull = value => (typeof value === 'string' && value.length > 0 ? value : null);
export { stringOrNull };

export const numberOrNull = value => (Number.isFinite(value) ? value : null);

export const nowSec = () => Date.now() / 1000;
export const nowMs = () => Date.now();

/** Atomic JSON write: temp file in the same directory, then rename. */
export async function writeJsonAtomic(file, value) {
  await fs.mkdir(path.dirname(file), { recursive: true });
  const temp = `${file}.${process.pid}.tmp`;
  await fs.writeFile(temp, `${JSON.stringify(value, null, 2)}\n`, 'utf8');
  await fs.rename(temp, file);
}

/**
 * Exclusive JSON publication for the attempt request: a caller that finds the
 * target already present refuses, so a crash or a duplicate call can never
 * create a second request for one attempt. The temp file itself is created
 * with `wx`, and a fresh random suffix keeps a stale temp from blocking.
 */
export async function writeJsonExclusive(file, value) {
  await fs.mkdir(path.dirname(file), { recursive: true });
  const temp = `${file}.${process.pid}.${randomUUID().slice(0, 8)}.new`;
  let handle;
  try {
    handle = await fs.open(temp, 'wx');
  } catch (error) {
    if (error?.code === 'EEXIST') {
      await fs.rm(temp, { force: true });
      handle = await fs.open(temp, 'wx');
    } else {
      throw error;
    }
  }
  try {
    await handle.writeFile(`${JSON.stringify(value, null, 2)}\n`, 'utf8');
    await handle.sync();
  } finally {
    await handle.close();
  }
  await fs.rename(temp, file);
}

/** Read JSON, returning null for a missing or unreadable file. */
export async function readJson(file) {
  try {
    return JSON.parse(await fs.readFile(file, 'utf8'));
  } catch {
    return null;
  }
}

/** Atomic raw-text write for the attempt error log. */
export async function writeTextAtomic(file, text) {
  await fs.mkdir(path.dirname(file), { recursive: true });
  const temp = `${file}.${process.pid}.tmp`;
  await fs.writeFile(temp, text, 'utf8');
  await fs.rename(temp, file);
}

/** Windows paths compare case-insensitively; everything else byte-exact. */
export const normalizePath = value => {
  const text = stringOrNull(value);
  if (text === null) return null;
  const trimmed = text.replace(/[\\/]+$/, '');
  return process.platform === 'win32' ? trimmed.toLowerCase() : trimmed;
};

/**
 * The Conductor project root for a session: the nearest ancestor of `cwd`
 * that carries a `.conductor` directory, else the cwd itself. The exchange
 * directory is `<root>/.conductor/dsh` — the same mailbox location the
 * existing executor adapter uses.
 */
export function projectRootFor(cwd) {
  const start = stringOrNull(cwd);
  if (start === null) return null;
  let current = path.resolve(start);
  while (true) {
    if (existsSync(path.join(current, '.conductor'))) return current;
    const parent = path.dirname(current);
    if (parent === current) return path.resolve(start);
    current = parent;
  }
}

export const exchangeDirFor = root => (root === null ? null : path.join(root, '.conductor', 'dsh'));

/**
 * A stable profile identity, never a PID. Preference order (the same one the
 * shipped executor uses, because each source is stable but only some
 * distinguish two profiles on one machine):
 *   1. `DSH_PROFILE_DIR` — set by profile-launched shells; the exact profile.
 *   2. `DSH_PROFILE` — the profile name.
 *   3. The install path when the module was loaded from inside a profile's
 *      `node_modules` — the bundle then lives in exactly one profile.
 *   4. The package's own path, labelled as an install-path identity so a
 *      multi-profile conflict stays diagnosable instead of silently merging.
 */
export function profileId() {
  const fromEnv = stringOrNull(process.env.DSH_PROFILE_DIR);
  if (fromEnv !== null) return fromEnv;
  const fromName = stringOrNull(process.env.DSH_PROFILE);
  if (fromName !== null) return `profile:${fromName}`;
  // <profile>/node_modules/<name> -> <profile>
  const marker = `${path.sep}node_modules${path.sep}`;
  const at = PACKAGE_ROOT.lastIndexOf(marker);
  if (at > 0) return PACKAGE_ROOT.slice(0, at);
  return `install:${PACKAGE_ROOT}`;
}

/** SHA-256 over this package's runtime files: what is actually loaded. */
export async function loadedRevision(files) {
  const hash = createHash('sha256');
  for (const file of files) {
    try {
      hash.update(path.basename(file));
      hash.update(await fs.readFile(file));
    } catch {
      hash.update(`${path.basename(file)}:unreadable`);
    }
  }
  return `sha256:${hash.digest('hex')}`;
}

export const HERE = path.dirname(fileURLToPath(import.meta.url));
/**
 * The package root. This file sits at the package root in the flat layout; the
 * `package.json` check keeps the value correct if a module later moves into a
 * subdirectory (the shipped executor's `src/` layout).
 */
export const PACKAGE_ROOT = existsSync(path.join(HERE, 'package.json'))
  ? HERE
  : path.resolve(HERE, '..');

/** One control-style error; the transports map it to an HTTP status. */
export class BridgeError extends Error {
  constructor(code, message, options = {}) {
    super(message);
    this.code = code;
    this.status = options.status ?? 500;
    this.retryable = options.retryable === true;
    this.details = options.details ?? null;
  }
}

export const describeError = error => (error instanceof Error ? error.message : String(error));

export const isLoopbackUrl = value => {
  try {
    const url = new URL(value);
    return url.hostname === '127.0.0.1' || url.hostname === 'localhost' || url.hostname === '::1'
      || url.hostname === '[::1]';
  } catch {
    return false;
  }
};
