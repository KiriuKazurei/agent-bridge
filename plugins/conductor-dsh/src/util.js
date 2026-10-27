// Shared primitives: canonical revisions, atomic files, control errors, redaction.
// No business state lives here; every module derives its facts from the mailbox,
// the native runtime, or an acknowledged Conductor response.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { createHash, randomUUID } from 'node:crypto';

/** Fixed control-plane limits from the specification (section 5.1). */
export const LIMITS = Object.freeze({
  envelope_bytes: 64 * 1024,
  snapshot_bytes: 1024 * 1024,
  events_per_batch: 100,
  command_poll_seconds: 20,
});

const SECRET_NAME = /key|password|secret|token|credential|authorization/i;

/** UTC Unix seconds, optionally fractional. All wire times use this clock. */
export const nowSec = () => Date.now() / 1000;

/** True for an owned plain object (not an array, not null). */
export function isRecord(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function deepEqual(left, right) {
  return JSON.stringify(canonical(left)) === JSON.stringify(canonical(right));
}

/**
 * Deterministic JSON: object keys in lexical order, arrays ordered as given.
 * Non-JSON values become null so a revision never depends on a JS-only shape.
 */
export function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (!isRecord(value)) return value === undefined ? null : value;
  const out = {};
  for (const key of Object.keys(value).sort()) out[key] = canonical(value[key]);
  return out;
}

/** Content revision: sha256 over canonical JSON. Time and heartbeats must not change it. */
export function contentRevision(value) {
  return 'sha256:' + createHash('sha256').update(JSON.stringify(canonical(value))).digest('hex');
}

export const sha256Hex = text => createHash('sha256').update(text).digest('hex');

/**
 * Project path identity: realpath plus Windows-case folding. Directory junctions
 * and differing letter case resolve to one key, so a worktree never looks like a
 * second project and two spellings never take two locks.
 */
export async function projectKey(candidate) {
  const real = await fs.realpath(candidate);
  return process.platform === 'win32' ? real.toLowerCase() : real;
}

/** Same folding for arbitrary paths used in comparisons and ownership checks. */
export const pathKey = value => (process.platform === 'win32' ? String(value).toLowerCase() : String(value));

/** Relative path from a project root, fold-aware. */
export function relativeWithin(project, target) {
  return path.relative(project, target);
}

/** Atomic JSON write with the Windows rename-while-held retry the mailbox needs. */
export async function atomicWrite(file, value, owner = randomUUID()) {
  const temp = `${file}.${owner}.new`;
  await fs.writeFile(temp, JSON.stringify(value), 'utf8');
  for (let retry = 0; ; retry++) {
    try { await fs.rename(temp, file); return; }
    catch (error) {
      if (process.platform !== 'win32' || !['EPERM', 'EBUSY'].includes(error.code) || retry === 2) {
        await fs.rm(temp, { force: true }).catch(() => {});
        throw error;
      }
      await new Promise(resolve => setTimeout(resolve, 25 * (retry + 1)));
    }
  }
}

/** Best-effort read of a JSON file; absent or malformed files report undefined. */
export async function readJson(file) {
  try { return JSON.parse(await fs.readFile(file, 'utf8')); }
  catch { return undefined; }
}

/**
 * Control-plane and tool failure with a spec code. `source` separates the
 * plugin, the Conductor core, and the native runtime; `retryable` only says the
 * control request may be re-sent, it never grants a task retry.
 */
export class BridgeError extends Error {
  constructor(code, message, { source = 'plugin', retryable = false, retry_at = null, details = null, status } = {}) {
    super(message);
    this.name = 'BridgeError';
    this.code = code;
    this.source = source;
    this.retryable = retryable;
    this.retry_at = retry_at;
    this.details = details;
    this.status = status ?? STATUS_BY_CODE[code] ?? 503;
  }
  toResult(requestId = null) {
    return {
      ok: false,
      request_id: requestId,
      error: {
        code: this.code,
        message: this.message,
        source: this.source,
        retryable: this.retryable,
        retry_at: this.retry_at,
        details: this.details,
      },
    };
  }
}

/** Error codes and the HTTP status the control plane must answer with. */
export const STATUS_BY_CODE = Object.freeze({
  invalid_args: 400,
  unsupported_version: 400,
  unauthorized: 401,
  not_owner: 403,
  binding_conflict: 409,
  revision_conflict: 409,
  approval_binding: 409,
  project_busy: 409,
  catalog_stale: 422,
  route_not_found: 422,
  unsupported_option: 422,
  operation_unknown: 422,
  model_cooling_down: 429,
  capability_unavailable: 503,
  external_host_action_required: 503,
  plugin_offline: 503,
  runtime_missing: 503,
  control_unavailable: 503,
});

export const bridgeError = (code, message, options) => new BridgeError(code, message, options);

/** Stable identifier for one delivery of a message. */
export const newMessageId = (prefix = 'message') => `${prefix}-${randomUUID()}`;

/** Loopback-only URL test used for every discovered local service. */
export function isLoopbackUrl(value) {
  if (typeof value !== 'string') return false;
  let url;
  try { url = new URL(value); } catch { return false; }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return false;
  return ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname);
}

/** Reject any path that leaves the owning directory (used for exported reports). */
export function containedPath(root, candidate) {
  const relative = path.relative(root, candidate);
  if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) return undefined;
  return candidate;
}

/**
 * Redact a value for diagnostics: credential-shaped keys, long free text, and
 * anything the specification forbids in a heartbeat, catalog, or export.
 * Depth-limited so a malformed object cannot recurse forever.
 */
export function redact(value, options = {}, depth = 0) {
  const { drop = [], text = 240, maxDepth = 8 } = options;
  if (depth >= maxDepth) return '[truncated]';
  if (Array.isArray(value)) return value.slice(0, 200).map(item => redact(item, { drop, text, maxDepth }, depth + 1));
  if (!isRecord(value)) {
    if (typeof value === 'string') return value.length > text ? `${value.slice(0, text)}…[redacted ${value.length - text}]` : value;
    if (typeof value === 'number' || typeof value === 'boolean' || value === null) return value;
    return String(value);
  }
  const out = {};
  for (const [key, item] of Object.entries(value)) {
    if (SECRET_NAME.test(key) || drop.includes(key)) { out[key] = '[redacted]'; continue; }
    out[key] = redact(item, { drop, text, maxDepth }, depth + 1);
  }
  return out;
}

/**
 * Free-text fields that must never reach a catalog, heartbeat, or export.
 * `reason` is deliberately absent: a diagnostic reason such as
 * "no native parent session bound yet" is a fact, while an approval's reason is
 * dropped at its own call site (the approval snapshot passes an explicit drop).
 */
export const DROP_KEYS = Object.freeze([
  'prompt', 'plugin_token', 'token', 'command', 'arguments', 'result',
  'user_reply', 'error_path', 'env', 'headers', 'content', 'body',
]);

/** Fields dropped only where a native approval payload is rendered. */
export const APPROVAL_DROP_KEYS = Object.freeze([...DROP_KEYS, 'reason']);

/**
 * Fail loudly when a value would not survive JSON round-tripping.
 *
 * `JSON.stringify(Promise)` and `JSON.stringify(function)` both produce `{}`
 * or `undefined` silently — the exact bug class that once shipped a panel
 * field as `{}`. Contracts are checked at the boundary instead: a method that
 * returns something non-serializable is a coding error with a named path.
 */
export function assertJsonable(value, path = 'value', depth = 0) {
  if (value === null || value === undefined) return;
  if (depth > 8) return; // bounded walk; the shapes this plugin returns are shallow
  switch (typeof value) {
    case 'string':
    case 'number':
    case 'boolean':
      return;
    case 'function':
    case 'symbol':
    case 'bigint':
      throw new TypeError(`non-serializable ${typeof value} at ${path}`);
    case 'object':
    default: {
      if (typeof value.then === 'function') throw new TypeError(`unresolved Promise at ${path} (await it before returning)`);
      if (Array.isArray(value)) {
        value.forEach((item, index) => assertJsonable(item, `${path}[${index}]`, depth + 1));
        return;
      }
      for (const [key, item] of Object.entries(value)) assertJsonable(item, `${path}.${key}`, depth + 1);
    }
  }
}

/** One-line summary of an unknown thrown value, without trusting its coercion. */
export function describeError(value) {
  if (value instanceof BridgeError) return `${value.code}: ${value.message}`;
  try {
    if (value instanceof Error) {
      const cause = value.cause instanceof Error ? ` <- ${value.cause.name}: ${value.cause.message}` : '';
      return `${value.name}: ${value.message}${cause}`;
    }
    return String(value);
  } catch { return '<unrenderable error>'; }
}

/** Bounded promise: never leaves an operation waiting on a silent peer. */
export async function withTimeout(promise, ms, label = 'operation') {
  let timer;
  try {
    return await Promise.race([
      Promise.resolve(promise),
      new Promise((_, reject) => { timer = setTimeout(() => reject(bridgeError('control_unavailable', `${label} timed out after ${ms}ms`, { retryable: true })), ms); }),
    ]);
  } finally { if (timer) clearTimeout(timer); }
}

export const delay = (ms, signal) => new Promise((resolve, reject) => {
  const timer = setTimeout(() => { signal?.removeEventListener('abort', onAbort); resolve(); }, ms);
  timer.unref?.();
  function onAbort() { clearTimeout(timer); reject(signal.reason); }
  signal?.addEventListener('abort', onAbort, { once: true });
});

/**
 * Profile identity source. Never a PID.
 *
 * Preference order matters because each source is stable across restarts but
 * only some distinguish two profiles on one machine:
 *   1. `DSH_PROFILE_DIR` — set by profile-launched shells; the exact profile.
 *   2. The plugin's own installation path — a bundle lives inside exactly one
 *      profile (`<profile>/node_modules/conductor-dsh` or
 *      `<profile>/plugin-packages/...`), so it identifies that profile even
 *      when the Host process carries no environment marker.
 *   3. The DSH home directory — last resort, explicitly labelled as shared, so
 *      a multi-profile conflict can be diagnosed instead of silently merging.
 */
export function profileRootHint(packageRoot) {
  const fromEnv = process.env.DSH_PROFILE_DIR;
  if (typeof fromEnv === 'string' && fromEnv.trim()) {
    return { profile_dir: fromEnv.trim(), source: 'DSH_PROFILE_DIR', shared: false };
  }
  const fromName = process.env.DSH_PROFILE;
  if (typeof fromName === 'string' && fromName.trim()) {
    return { profile_dir: `profile:${fromName.trim()}`, source: 'DSH_PROFILE', shared: false };
  }
  if (typeof packageRoot === 'string' && packageRoot) {
    return { profile_dir: `install:${packageRoot}`, source: 'package-install-path', shared: false };
  }
  return { profile_dir: path.join(os.homedir(), '.dsh'), source: 'home-fallback', shared: true };
}
