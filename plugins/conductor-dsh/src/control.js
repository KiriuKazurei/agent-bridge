// Control plane client. Conductor serves `/api/bridge/v1/*`; every call here is
// written to the specification's contract and degrades to an explicit
// `control_unavailable` fact when the discovery file or the service is missing.
// Nothing is faked as healthy, and the legacy mailbox + approval v1 channels
// keep working without it.
//
// The outbox is the only durable queue of observations this plugin owns. It is
// deliberately boring: one owner per file, one mutation at a time, persist
// before send, and renumber only when the sequence is provably safe. A
// possibly-delivered event keeps its sequence and event id until the server
// acknowledges it; a lost response is retried, never re-invented.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { LIMITS, bridgeError, nowSec, readJson, canonical, contentRevision, newMessageId,
  isLoopbackUrl, describeError, redact, DROP_KEYS } from './util.js';

const PROTOCOL = 'conductor-dsh-control';
const VERSION = 1;
const API_VERSION = 'bridge-control/1';

/** Event types that only describe the newest state; older copies are redundant. */
const COALESCED_TYPES = new Set(['plugin.heartbeat', 'catalog.changed', 'sessions.changed']);
/** The server refuses a batch larger than this, and its sequence must be contiguous. */
const MAX_ENTRIES = 500;
/** A catalog revision is republished on this interval even when unchanged. */
const CATALOG_RENEW_SECONDS = 30;

const clone = value => JSON.parse(JSON.stringify(value));
const isPositiveInteger = value => Number.isSafeInteger(value) && value > 0;

/**
 * Durable observation outbox. Every mutation is serialized on one promise
 * chain, persisted atomically, and rolled back in memory when the write fails.
 * The sequence namespace belongs to one activation (`instanceId`); a different
 * activation loading the file keeps the unconfirmed events and renumbers them
 * from 1, because the new server has never seen the old floor.
 */
export class Outbox {
  constructor({ file, instanceId = null, logger } = {}) {
    this.file = file;
    this.instanceId = instanceId;
    this.logger = logger;
    this.entries = [];
    this.nextSeq = 1;
    this.ackedSeq = 0;
    this.loaded = false;
    this.gaps = 0;
    this.activationReset = false;
    this.previousInstanceId = null;
    this.blockedReason = null;
    this.chain = Promise.resolve();
    this.writeSerial = 0;
  }

  /** Serialize every public mutation; a failed mutation never breaks the chain. */
  #serialize(operation) {
    const next = this.chain.then(operation, operation);
    this.chain = next.then(() => undefined, () => undefined);
    return next;
  }

  async load() {
    return await this.#serialize(() => this.#load());
  }

  async #load() {
    if (this.loaded) return;
    this.loaded = true;
    const stored = await readJson(this.file);
    if (!stored || stored.version !== 1) return;
    const storedAcked = Number.isSafeInteger(stored.acked_seq) && stored.acked_seq > 0 ? stored.acked_seq : 0;
    const storedNext = Number.isSafeInteger(stored.next_seq) && stored.next_seq > 0 ? stored.next_seq : 1;
    const storedInstance = typeof stored.plugin_instance_id === 'string' && stored.plugin_instance_id
      ? stored.plugin_instance_id : null;
    const rawEntries = Array.isArray(stored.entries) ? stored.entries : [];
    this.entries = this.#normalizeEntries(rawEntries);
    this.gaps = Number.isSafeInteger(stored.gaps) && stored.gaps > 0 ? stored.gaps : 0;

    if (this.instanceId && storedInstance && storedInstance !== this.instanceId) {
      // A new activation has a new server-side identity. Keep only what was not
      // acknowledged by the previous server and start a fresh sequence from 1.
      this.previousInstanceId = storedInstance;
      this.activationReset = true;
      this.ackedSeq = 0;
      this.entries = this.#normalizeEntries(rawEntries).filter(entry => entry.seq > storedAcked);
      this.#renumber(0);
      this.nextSeq = this.entries.length + 1;
      this.blockedReason = null;
      await this.#persist();
      return;
    }

    this.ackedSeq = storedAcked;
    this.entries = this.entries.filter(entry => entry.seq > this.ackedSeq);
    const lastSeq = this.entries.at(-1)?.seq ?? 0;
    this.nextSeq = Math.max(storedNext, this.ackedSeq + 1, lastSeq + 1);
    if (this.entries.length > MAX_ENTRIES) this.#compact();
    if (this.entries.length > 0 && this.entries[0].seq !== this.ackedSeq + 1) this.#resolveHole();
    if (this.entries.length > 0) this.nextSeq = Math.max(this.nextSeq, this.entries.at(-1).seq + 1);
  }

  #normalizeEntries(rawEntries) {
    const entries = [];
    for (const item of rawEntries) {
      if (!item || typeof item !== 'object') continue;
      if (!isPositiveInteger(item.seq)) continue;
      entries.push({ ...item, seq: Number(item.seq), sent: item.sent === true });
    }
    entries.sort((left, right) => left.seq - right.seq);
    return entries;
  }

  #snapshot() {
    return {
      entries: clone(this.entries), nextSeq: this.nextSeq, ackedSeq: this.ackedSeq,
      gaps: this.gaps, activationReset: this.activationReset,
      previousInstanceId: this.previousInstanceId, blockedReason: this.blockedReason,
    };
  }

  #restore(snapshot) {
    this.entries = snapshot.entries;
    this.nextSeq = snapshot.nextSeq;
    this.ackedSeq = snapshot.ackedSeq;
    this.gaps = snapshot.gaps;
    this.activationReset = snapshot.activationReset;
    this.previousInstanceId = snapshot.previousInstanceId;
    this.blockedReason = snapshot.blockedReason;
  }

  /** Renumber every retained entry so the server sees a contiguous prefix. */
  #renumber(ackedSeq) {
    let seq = ackedSeq + 1;
    for (const entry of this.entries) {
      if (entry.seq !== seq) entry.sent = false;
      entry.seq = seq;
      seq += 1;
    }
    this.nextSeq = seq;
  }

  #resolveHole() {
    const expected = this.ackedSeq + 1;
    if (this.entries.length === 0 || this.entries[0].seq === expected) return;
    if (this.entries.some(entry => entry.sent)) {
      this.blockedReason = `sequence_hole: waiting for acknowledgement of seq ${expected}`;
      return;
    }
    this.gaps += 1;
    this.logger?.warn?.(`conductor-dsh outbox: closed a never-sent hole before seq ${this.entries[0].seq}`);
    this.#renumber(this.ackedSeq);
  }

  /**
   * Keep every receipt-bearing event and only the newest copy of each
   * coalescible type. Renumbering is allowed only when no dropped event might
   * already be on the wire; a possibly-delivered event is never rewritten.
   */
  #compact() {
    if (this.blockedReason || this.entries.length <= 1) return false;
    const latest = new Map();
    const receipts = [];
    for (const entry of this.entries) {
      if (COALESCED_TYPES.has(entry.type)) latest.set(entry.type, entry);
      else receipts.push(entry);
    }
    const keepIds = new Set([...receipts, ...latest.values()].map(entry => entry.event_id));
    const dropped = this.entries.filter(entry => !keepIds.has(entry.event_id));
    if (dropped.length === 0) return false;
    if (dropped.some(entry => entry.sent)) return false;  // cannot prove it was not delivered
    const kept = this.entries.filter(entry => keepIds.has(entry.event_id));
    const before = kept.map(entry => entry.seq);
    this.entries = kept;
    this.gaps += dropped.length;
    this.logger?.warn?.(`conductor-dsh outbox: coalesced ${dropped.length} observation(s) before seq ${this.entries[0]?.seq ?? '-'}`);
    this.#renumber(this.ackedSeq);
    // `#renumber` only changes entries whose number moved.
    const renumbered = this.entries.some((entry, index) => entry.seq !== before[index]);
    if (!renumbered) this.nextSeq = Math.max(this.nextSeq, this.ackedSeq + this.entries.length + 1);
    return true;
  }

  async #persist() {
    const temp = `${this.file}.${process.pid}.${this.writeSerial += 1}.tmp`;
    await fs.mkdir(path.dirname(this.file), { recursive: true });
    const document = {
      version: 1, plugin_instance_id: this.instanceId, next_seq: this.nextSeq,
      acked_seq: this.ackedSeq, gaps: this.gaps, blocked_reason: this.blockedReason,
      entries: this.entries,
    };
    await fs.writeFile(temp, JSON.stringify(document), 'utf8');
    try {
      await fs.rename(temp, this.file);
    } catch (error) {
      await fs.rm(temp, { force: true }).catch(() => {});
      throw error;
    }
  }

  /** Persist current state; public so a caller can flush a pending activation rewrite. */
  async persist() {
    return await this.#serialize(async () => {
      await this.#load();
      const snapshot = this.#snapshot();
      try { await this.#persist(); }
      catch (error) { this.#restore(snapshot); throw error; }
    });
  }

  /** Persist first, then send: an event that was not written is never claimed. */
  async append({ type, payload, entity = null, requestId = null }) {
    return await this.#serialize(async () => {
      await this.#load();
      const snapshot = this.#snapshot();
      try {
        const event = {
          seq: this.nextSeq++, event_id: newMessageId('event'), occurred_at: nowSec(),
          type, entity: entity ?? null, data: payload, request_id: requestId ?? null,
          message_id: newMessageId(), sent: false,
        };
        this.entries.push(event);
        if (this.entries.length > MAX_ENTRIES) this.#compact();
        await this.#persist();
        return this.entries.find(entry => entry.event_id === event.event_id) ?? event;
      } catch (error) {
        this.#restore(snapshot);
        throw error;
      }
    });
  }

  pending() { return this.entries.filter(entry => entry.seq > this.ackedSeq); }

  /** Batches of at most `max` contiguous entries. */
  batches(max = LIMITS.events_per_batch) {
    const pending = this.pending().sort((left, right) => left.seq - right.seq);
    const out = [];
    for (let index = 0; index < pending.length; index += max) out.push(pending.slice(index, index + max));
    return out;
  }

  /** Read-only next batch; a blocked hole has no batch to offer. */
  nextBatch(max = LIMITS.events_per_batch) {
    if (this.blockedReason) return [];
    return this.pending().sort((left, right) => left.seq - right.seq).slice(0, max);
  }

  /**
   * Select and mark one batch in a single serialized mutation. A flush that
   * crashes after this returns retries the same seq/event ids; a concurrent
   * flush sees `sent` but still resends only through a later batch selection.
   */
  async takeBatch(max = LIMITS.events_per_batch) {
    return await this.#serialize(async () => {
      await this.#load();
      if (this.blockedReason) return [];
      // Only a backlog larger than one batch is worth coalescing. A normal
      // handful of pending events is delivered as written, receipts included.
      if (this.entries.length > LIMITS.events_per_batch) this.#compact();
      const batch = this.pending().sort((left, right) => left.seq - right.seq).slice(0, max);
      if (batch.length === 0) return [];
      const snapshot = this.#snapshot();
      try {
        for (const entry of batch) entry.sent = true;
        await this.#persist();
        return batch;
      } catch (error) {
        this.#restore(snapshot);
        throw error;
      }
    });
  }

  /** Mark events as possibly delivered without changing their sequence. */
  async markSent(eventIds) {
    return await this.#serialize(async () => {
      await this.#load();
      const wanted = new Set(Array.isArray(eventIds) ? eventIds : []);
      let changed = 0;
      for (const entry of this.entries) {
        if (wanted.has(entry.event_id) && entry.sent !== true) { entry.sent = true; changed += 1; }
      }
      if (changed > 0) await this.#persist();
      return changed;
    });
  }

  async acknowledge(ackedSeq) {
    return await this.#serialize(async () => {
      await this.#load();
      if (!Number.isSafeInteger(ackedSeq) || ackedSeq <= this.ackedSeq) return false;
      const snapshot = this.#snapshot();
      try {
        this.ackedSeq = Math.min(ackedSeq, this.nextSeq - 1);
        this.entries = this.entries.filter(entry => entry.seq > this.ackedSeq);
        if (this.entries.length === 0) this.nextSeq = this.ackedSeq + 1;
        await this.#persist();
        return true;
      } catch (error) {
        this.#restore(snapshot);
        throw error;
      }
    });
  }

  /**
   * A server-reported gap (`gap_from`) means it accepted everything below it.
   * Drop that prefix, then close a never-sent hole by renumbering; a hole that
   * contains a possibly-delivered event is reported as blocked instead.
   */
  async noteGap(gapFrom) {
    return await this.#serialize(async () => {
      await this.#load();
      if (!Number.isSafeInteger(gapFrom) || gapFrom <= 1) {
        return { dropped: 0, renumbered: 0, blocked: Boolean(this.blockedReason) };
      }
      const floor = Math.min(gapFrom - 1, this.nextSeq - 1);
      if (floor <= this.ackedSeq) return { dropped: 0, renumbered: 0, blocked: Boolean(this.blockedReason) };
      const snapshot = this.#snapshot();
      try {
        const dropped = this.entries.filter(entry => entry.seq <= floor).length;
        this.ackedSeq = floor;
        this.entries = this.entries.filter(entry => entry.seq > floor);
        let renumbered = 0;
        if (this.entries.length > 0 && this.entries[0].seq !== this.ackedSeq + 1) {
          if (this.entries.some(entry => entry.sent)) {
            this.blockedReason = `sequence_hole: waiting for acknowledgement of seq ${this.ackedSeq + 1}`;
            this.gaps += 1;
          } else {
            renumbered = this.entries.length;
            this.#renumber(this.ackedSeq);
          }
        }
        if (this.entries.length === 0) this.nextSeq = this.ackedSeq + 1;
        await this.#persist();
        return { dropped, renumbered, blocked: Boolean(this.blockedReason) };
      } catch (error) {
        this.#restore(snapshot);
        throw error;
      }
    });
  }

  gapDetected(ackedSeq) {
    const expected = this.ackedSeq + 1;
    return Number.isSafeInteger(ackedSeq) && ackedSeq >= expected;
  }
}

/**
 * Snapshot renewal schedule. A revision alone cannot decide whether to
 * republish: the Conductor server keeps snapshots in memory with a short TTL,
 * so an unchanged revision is renewed before the negotiated window expires.
 */
export class SnapshotCadence {
  reset() {
    this.sessions = null;
    this.catalog = null;
  }

  sessionsDue({ revision, now, staleAfter = 10 }) {
    if (!this.sessions || this.sessions.revision !== revision) return true;
    const window = Math.max(1, Number(staleAfter) - 5);
    return now - this.sessions.at >= window;
  }

  markSessions({ revision, now }) { this.sessions = { revision, at: now }; }

  catalogDue({ revision, signature, now }) {
    if (!this.catalog) return true;
    if (this.catalog.signature !== signature || this.catalog.revision !== revision) return true;
    return now - this.catalog.at >= CATALOG_RENEW_SECONDS;
  }

  markCatalog({ revision, signature, now }) { this.catalog = { revision, signature, at: now }; }
}

/**
 * The receipt vocabulary is the server's, not the operation ledger's. The
 * plugin says `accepted` when it stored a request; the control plane calls
 * that `received`. A blocked operation is a failure, never an invented success.
 */
const RECEIPT_STATUS = Object.freeze({
  accepted: 'received', received: 'received', running: 'running',
  succeeded: 'succeeded', completed: 'succeeded', failed: 'failed', blocked: 'failed',
  cancelled: 'failed', unknown: 'unknown',
});

export function receiptStatus(status) {
  return RECEIPT_STATUS[status] ?? 'unknown';
}

export class ControlClient {
  constructor({ ctx, config, identity, health, logger, project }) {
    this.ctx = ctx;
    this.config = config;
    this.identity = identity;
    this.health = health;
    this.logger = logger;
    this.project = project;
    this.discoveryFile = path.join(project, '.conductor', 'bridge-control.json');
    this.descriptor = null;
    this.descriptorError = 'discovery_missing';
    this.connection = null;
    this.reconnectRequested = false;
    this.outbox = new Outbox({ file: path.join(project, '.conductor', 'dsh', 'control-outbox.json'),
      instanceId: identity?.instanceId ?? null, logger });
    this.pollAbort = null;
    this.stopped = false;
    this.commandCursor = 0;
    this.handledCommands = new Map();
    this.capabilities = [];
    this.flushChain = Promise.resolve();
  }

  /** Read `.conductor/bridge-control.json`; absence is a normal degraded state. */
  async discover() {
    let raw;
    try { raw = JSON.parse(await fs.readFile(this.discoveryFile, 'utf8')); }
    catch (error) {
      this.descriptor = null;
      this.descriptorError = error.code === 'ENOENT' ? 'discovery_missing' : `discovery_invalid: ${describeError(error)}`;
      this.health.set('control_plane', 'disabled', { reason: this.descriptorError,
        note: 'the control plane is optional in this version; mailbox and approval v1 remain authoritative' });
      return null;
    }
    if (raw?.version !== 1) {
      this.descriptor = null;
      this.descriptorError = `unsupported_descriptor_version: ${String(raw?.version)}`;
      this.health.set('control_plane', 'blocked', { reason: this.descriptorError });
      return null;
    }
    if (raw.api_version !== API_VERSION) {
      this.descriptor = null;
      this.descriptorError = `unsupported_api_version: ${String(raw.api_version)}`;
      this.health.set('control_plane', 'blocked', { reason: this.descriptorError });
      return null;
    }
    if (!isLoopbackUrl(raw.base_url)) {
      this.descriptor = null;
      this.descriptorError = 'non_loopback_base_url';
      this.health.set('control_plane', 'blocked', { reason: this.descriptorError });
      return null;
    }
    if (typeof raw.expires_at === 'number' && raw.expires_at <= nowSec()) {
      this.descriptor = null;
      this.descriptorError = 'descriptor_expired';
      this.health.set('control_plane', 'blocked', { reason: this.descriptorError, expires_at: raw.expires_at });
      return null;
    }
    if (typeof raw.plugin_token !== 'string' || !raw.plugin_token) {
      this.descriptor = null;
      this.descriptorError = 'missing_plugin_token';
      this.health.set('control_plane', 'blocked', { reason: this.descriptorError });
      return null;
    }
    this.descriptor = raw;
    this.descriptorError = null;
    return raw;
  }

  /**
   * A descriptor that names another service instance, endpoint or token is not
   * an endpoint we may keep calling. Registration is the only way back.
   */
  async #requireCurrentDescriptor() {
    if (!this.descriptor) {
      throw bridgeError('control_unavailable',
        `Conductor control plane is unavailable (${this.descriptorError ?? 'unknown'})`,
        { status: 503, retryable: true, details: { discovery: this.descriptorError } });
    }
    if (!this.connection) return;
    const raw = await readJson(this.discoveryFile);
    // A missing file is not proof the endpoint died: the descriptor TTL and the
    // server's own liveness govern that. A present but different descriptor is
    // a different service epoch and may not receive this registration's calls.
    if (!raw) return;
    const changed = raw.instance_id !== this.descriptor.instance_id
      || raw.base_url !== this.descriptor.base_url || raw.plugin_token !== this.descriptor.plugin_token;
    if (!changed) return;
    this.#requireReRegistration();
  }

  #requireReRegistration() {
    this.descriptor = null;
    this.connection = null;
    this.reconnectRequested = true;
    this.health.set('control_plane', 'degraded', { reason: 'server instance changed; re-registration required' });
    throw bridgeError('control_unavailable',
      'control plane re-registration required after the server instance changed',
      { status: 503, retryable: true, details: { rediscovery: true } });
  }

  /** One envelope, exactly the specified fields, plus the per-type payload. */
  envelope({ type, payload, requestId = null, connectionId = null }) {
    return {
      protocol: PROTOCOL,
      version: VERSION,
      message_id: newMessageId(),
      request_id: requestId,
      project_id: this.descriptor?.project_id ?? path.basename(this.project),
      profile_id: this.identity.profileId,
      plugin_instance_id: this.identity.instanceId,
      connection_id: connectionId ?? this.connection?.connection_id ?? null,
      sent_at: nowSec(),
      type,
      payload,
    };
  }

  async #call(method, route, { body = null, signal = undefined, timeoutMs = 15000, checkDescriptor = true } = {}) {
    if (!this.descriptor) {
      const error = bridgeError('control_unavailable', `Conductor control plane is unavailable (${this.descriptorError ?? 'unknown'})`,
        { status: 503, retryable: true, details: { discovery: this.descriptorError } });
      this.health.set('control_plane', 'disabled', { reason: error.message });
      throw error;
    }
    if (checkDescriptor) await this.#requireCurrentDescriptor();
    const url = new URL(route, this.descriptor.base_url);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const onAbort = () => controller.abort();
    signal?.addEventListener('abort', onAbort, { once: true });
    try {
      const response = await fetch(url, {
        method,
        redirect: 'error',                       // never follow a redirect off loopback
        headers: {
          authorization: `Bearer ${this.descriptor.plugin_token}`,
          ...(body ? { 'content-type': 'application/json; charset=utf-8' } : {}),
          accept: 'application/json',
        },
        ...(body ? { body: JSON.stringify(body) } : {}),
        signal: controller.signal,
      });
      const text = await response.text();
      let parsed;
      try { parsed = text ? JSON.parse(text) : {}; } catch { parsed = null; }
      if (!response.ok) {
        const code = parsed?.error?.code ?? `http_${response.status}`;
        this.health.set('control_plane', 'degraded', { status: response.status, code });
        throw bridgeError(code, parsed?.error?.message ?? `control call failed with HTTP ${response.status}`,
          { status: response.status, retryable: response.status === 429 || response.status >= 500,
            details: parsed?.error?.details ?? null, source: 'conductor' });
      }
      this.health.set('control_plane', 'ok', { last_call: route, status: response.status });
      return parsed ?? {};
    } catch (error) {
      if (error?.name === 'AbortError') {
        throw bridgeError('control_unavailable', `control call ${route} timed out`, { status: 503, retryable: true });
      }
      if (error instanceof Error && error.code && typeof error.code === 'string' && !error.code.startsWith('ERR_')) throw error;
      const raw = await readJson(this.discoveryFile);
      const changed = Boolean(this.connection && this.descriptor && raw
        && (raw.instance_id !== this.descriptor.instance_id || raw.base_url !== this.descriptor.base_url
          || raw.plugin_token !== this.descriptor.plugin_token));
      if (changed) this.#requireReRegistration();
      this.health.set('control_plane', 'blocked', { reason: describeError(error) });
      throw bridgeError('control_unavailable', `control call ${route} failed: ${describeError(error)}`,
        { status: 503, retryable: true, details: { route, rediscovery: false } });
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', onAbort);
    }
  }

  /** Register this activation; capabilities are only what is actually live. */
  async register({ capabilities, owner, mode }) {
    const discovered = await this.discover();
    if (!discovered) throw bridgeError('control_unavailable', `Conductor control plane is unavailable (${this.descriptorError})`,
      { status: 503, retryable: true, details: { discovery: this.descriptorError } });
    // A fresh registration starts a new server epoch: snapshots must be
    // republished even when their revisions did not change.
    this.connection = null;
    const payload = this.identity.registerPayload({
      capabilities,
      mode,
      project_path: this.project,
      owner: { pid: owner.pid, process_started_at: owner.process_started_at, lock_owner: owner.lock_owner },
    });
    const result = await this.#call('POST', '/api/bridge/v1/register', {
      body: this.envelope({ type: 'register', payload }), checkDescriptor: false,
    });
    this.connection = {
      connection_id: result.connection_id ?? null,
      accepted_version: result.accepted_version ?? null,
      accepted_capabilities: Array.isArray(result.accepted_capabilities) ? result.accepted_capabilities : [],
      heartbeat_seconds: Number.isFinite(result.heartbeat_seconds) ? result.heartbeat_seconds : 2,
      stale_after_seconds: Number.isFinite(result.stale_after_seconds) ? result.stale_after_seconds : 10,
      server_instance_id: result.server_instance_id ?? discovered.instance_id ?? null,
      registered_at: nowSec(),
    };
    this.reconnectRequested = false;
    this.capabilities = this.connection.accepted_capabilities;
    this.health.set('control_plane', 'ok', { registered: true, accepted_version: this.connection.accepted_version,
      accepted_capabilities: this.connection.accepted_capabilities });
    return this.connection;
  }

  /** Publish one snapshot atomically; the server echoes the revision it kept. */
  async publishSnapshot(kind, payload) {
    if (!this.connection) throw bridgeError('control_unavailable', 'not registered with the control plane', { status: 503 });
    await this.#requireCurrentDescriptor();
    const body = this.envelope({ type: kind, payload });
    const bytes = Buffer.byteLength(JSON.stringify(body));
    const limit = kind === 'catalog.snapshot' || kind === 'sessions.snapshot' ? LIMITS.snapshot_bytes : LIMITS.envelope_bytes;
    if (bytes > limit) throw bridgeError('invalid_args', `${kind} exceeds ${limit} bytes`, { status: 413, details: { bytes, limit } });
    return await this.#call('POST', '/api/bridge/v1/snapshots', { body });
  }

  /** Flush outbox batches; only a contiguous ack_seq clears entries. */
  async flushEvents() {
    if (!this.connection) return { sent: 0, acked_seq: 0 };
    const run = async () => {
      await this.#requireCurrentDescriptor();
      await this.outbox.load();
      let sent = 0;
      for (;;) {
        if (this.stopped) break;
        const batch = await this.outbox.takeBatch();
        if (batch.length === 0) break;
        const body = this.envelope({ type: 'events.batch', payload: { events: batch } });
        let result;
        try {
          result = await this.#call('POST', '/api/bridge/v1/events/batch', { body });
        } catch (error) {
          // The selected events stay marked `sent`; the same seq/event ids are
          // retried after re-registration. Nothing is renumbered or dropped on
          // a response loss.
          throw error;
        }
        sent += batch.length;
        const ack = Number(result.ack_seq);
        if (Number.isSafeInteger(ack)) await this.outbox.acknowledge(ack);
        if (Number.isFinite(result.gap_from)) {
          await this.outbox.noteGap(Number(result.gap_from));
          this.logger.warn(`conductor-dsh outbox: server reports a gap from ${result.gap_from}`);
        }
        if (result.received === 0 && ack === this.outbox.ackedSeq) break;
      }
      return { sent, acked_seq: this.outbox.ackedSeq };
    };
    const next = this.flushChain.then(run, run);
    this.flushChain = next.then(() => undefined, () => undefined);
    return await next;
  }

  /**
   * Long-poll for commands addressed to this instance. Every command is
   * persisted by the core; a duplicate command_id returns its existing receipt.
   */
  async pollCommands({ waitSeconds = LIMITS.command_poll_seconds, onCommand, signal }) {
    if (!this.connection) return { commands: 0 };
    await this.#requireCurrentDescriptor();
    const route = `/api/bridge/v1/commands?connection_id=${encodeURIComponent(this.connection.connection_id)}`
      + `&after_seq=${String(this.commandCursor)}&wait_seconds=${String(waitSeconds)}`;
    const result = await this.#call('GET', route, { timeoutMs: (waitSeconds + 10) * 1000, signal });
    const commands = Array.isArray(result.commands) ? result.commands : [];
    for (const command of commands) {
      const id = command?.command_id;
      if (!id) continue;
      if (this.handledCommands.has(id)) {
        await this.#receipt(id, this.handledCommands.get(id)).catch(() => {});
        continue;
      }
      let receipt;
      try {
        receipt = await onCommand(command);
      } catch (error) {
        receipt = { status: 'failed', error: { code: error?.code ?? 'operation_failed', message: describeError(error) } };
      }
      this.handledCommands.set(id, receipt);
      await this.#receipt(id, receipt).catch(error => this.logger.warn(`conductor-dsh command receipt ${id}: ${describeError(error)}`));
      if (Number.isSafeInteger(command.command_seq)) this.commandCursor = Math.max(this.commandCursor, command.command_seq);
    }
    return { commands: commands.length, cursor: this.commandCursor };
  }

  async #receipt(commandId, result) {
    const body = this.envelope({
      type: 'command.result',
      requestId: result.operation_id ?? null,
      payload: {
        command_id: commandId,
        operation_id: result.operation_id ?? null,
        status: receiptStatus(result.status),
        observed_revision: result.observed_revision ?? null,
        result: result.result ?? null,
        error: result.error ?? null,
      },
    });
    return await this.#call('POST', `/api/bridge/v1/commands/${encodeURIComponent(commandId)}/result`, { body });
  }

  /** Read-only queries; they never dispatch work. */
  async healthReport() {
    return await this.#call('GET', `/api/bridge/v1/health`);
  }

  async models(profileId) {
    return await this.#call('GET', `/api/bridge/v1/models?profile_id=${encodeURIComponent(profileId)}`);
  }

  async sessions(profileId) {
    return await this.#call('GET', `/api/bridge/v1/sessions?profile_id=${encodeURIComponent(profileId)}`);
  }

  async mcp() {
    return await this.#call('GET', '/api/bridge/v1/mcp');
  }

  async operations(request) {
    return await this.#call('POST', '/api/bridge/v1/operations', {
      body: this.envelope({ type: 'operation.request', requestId: request.request_id, payload: request }),
    });
  }

  async operation(operationId) {
    return await this.#call('GET', `/api/bridge/v1/operations/${encodeURIComponent(operationId)}`);
  }

  async routes(request) {
    return await this.#call('POST', '/api/bridge/v1/routes', {
      body: this.envelope({ type: 'route.save', requestId: request.request_id, payload: request }),
    });
  }

  /** State for presence.json and the panel: never a green light by itself. */
  state() {
    return {
      available: Boolean(this.connection && this.descriptor),
      registered: Boolean(this.connection),
      connection_id: this.connection?.connection_id ?? null,
      accepted_version: this.connection?.accepted_version ?? null,
      discovery: this.descriptor ? 'ok' : this.descriptorError,
      heartbeat_seconds: this.connection?.heartbeat_seconds ?? null,
      server_instance_id: this.connection?.server_instance_id ?? null,
      reconnect_requested: this.reconnectRequested === true,
      outbox_pending: this.outbox.pending().length,
      last_success_at: this.health.get('control_plane').updated_at,
      degraded_note: this.connection ? null : 'legacy mailbox + approval v1 remain in use',
    };
  }

  async stop() {
    this.stopped = true;
    this.pollAbort?.abort();
  }
}

/** Snapshot body: exactly the fields the specification names for a catalog. */
export function catalogSnapshot(catalog) {
  const view = catalog.view();
  return {
    catalog_revision: view.catalog_revision,
    generated_at: view.generated_at,
    expires_at: view.expires_at,
    complete: view.complete,
    providers: view.providers,
  };
}

/** Snapshot body: sessions with role, state, bindability and blockers. */
export function sessionsSnapshot(sessions) {
  return { revision: contentRevision(sessions), sessions };
}

export const controlRedaction = value => redact(value, { drop: [...DROP_KEYS, 'plugin_token', 'token'] });
export const canonicalControl = canonical;
