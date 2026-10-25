// Control plane client. Conductor's `/api/bridge/v1/*` service is not part of
// the current server, so every call here is written to the specification's
// contract but degrades to an explicit `control_unavailable` fact when the
// discovery file or the service is missing. Nothing is faked as healthy, and the
// legacy mailbox + approval v1 channels keep working without it.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { LIMITS, bridgeError, nowSec, readJson, canonical, contentRevision, newMessageId, isLoopbackUrl, describeError, redact, DROP_KEYS } from './util.js';

const PROTOCOL = 'conductor-dsh-control';
const VERSION = 1;
const API_VERSION = 'bridge-control/1';

/** One durable outbox per plugin instance, acknowledged with contiguous seqs. */
export class Outbox {
  constructor({ file, logger }) {
    this.file = file;
    this.logger = logger;
    this.entries = [];
    this.nextSeq = 1;
    this.ackedSeq = 0;
    this.loaded = false;
  }

  async load() {
    if (this.loaded) return;
    this.loaded = true;
    const stored = await readJson(this.file);
    if (!stored || stored.version !== 1) return;
    this.entries = Array.isArray(stored.entries) ? stored.entries : [];
    this.nextSeq = Number.isSafeInteger(stored.next_seq) ? stored.next_seq : 1;
    this.ackedSeq = Number.isSafeInteger(stored.acked_seq) ? stored.acked_seq : 0;
  }

  /** Persist first, then send: an event that was not written is never claimed. */
  async append({ type, payload, entity = null, requestId = null }) {
    await this.load();
    const event = {
      seq: this.nextSeq++,
      event_id: newMessageId('event'),
      occurred_at: nowSec(),
      type,
      entity,
      data: payload,
      request_id: requestId,
      message_id: newMessageId(),
    };
    this.entries.push(event);
    // Bounded retention: heartbeats and snapshots coalesce, receipts never do.
    const keep = this.entries.filter(item => !['plugin.heartbeat', 'catalog.changed', 'sessions.changed'].includes(item.type));
    const coalesced = this.entries.filter(item => ['plugin.heartbeat', 'catalog.changed', 'sessions.changed'].includes(item.type));
    if (this.entries.length > 500) {
      this.entries = [...coalesced.slice(-50), ...keep.slice(-450)].sort((a, b) => a.seq - b.seq);
      this.entries.push({ ...event, seq: 0, _overflow: true });
      this.entries = this.entries.filter(item => item._overflow !== true);
    }
    await this.persist();
    return event;
  }

  pending() { return this.entries.filter(entry => entry.seq > this.ackedSeq); }

  /** Batches of at most `max` contiguous entries. */
  batches(max = LIMITS.events_per_batch) {
    const pending = this.pending().sort((a, b) => a.seq - b.seq);
    const out = [];
    for (let index = 0; index < pending.length; index += max) out.push(pending.slice(index, index + max));
    return out;
  }

  async acknowledge(ackedSeq) {
    if (!Number.isSafeInteger(ackedSeq) || ackedSeq <= this.ackedSeq) return false;
    this.ackedSeq = Math.min(ackedSeq, this.nextSeq - 1);
    this.entries = this.entries.filter(entry => entry.seq > this.ackedSeq);
    await this.persist();
    return true;
  }

  gapDetected(ackedSeq) {
    const expected = this.ackedSeq + 1;
    return Number.isSafeInteger(ackedSeq) && ackedSeq >= expected;
  }

  async persist() {
    const temp = `${this.file}.tmp`;
    await fs.mkdir(path.dirname(this.file), { recursive: true });
    await fs.writeFile(temp, JSON.stringify({ version: 1, next_seq: this.nextSeq, acked_seq: this.ackedSeq, entries: this.entries }), 'utf8');
    await fs.rename(temp, this.file);
  }
}

export class ControlClient {
  constructor({ ctx, config, identity, health, logger, project }) {
    this.ctx = ctx;
    this.config = config;
    this.identity = identity;
    this.health = health;
    this.logger = logger;
    this.project = project;
    this.descriptor = null;
    this.descriptorError = 'discovery_missing';
    this.connection = null;
    this.outbox = new Outbox({ file: path.join(project, '.conductor', 'dsh', 'control-outbox.json'), logger });
    this.pollAbort = null;
    this.stopped = false;
    this.commandCursor = 0;
    this.handledCommands = new Map();
    this.capabilities = [];
  }

  /** Read `.conductor/bridge-control.json`; absence is a normal degraded state. */
  async discover() {
    const file = path.join(this.project, '.conductor', 'bridge-control.json');
    let raw;
    try { raw = JSON.parse(await fs.readFile(file, 'utf8')); }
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
    if (raw.project_id !== undefined && path.parse(raw.project_id).name && raw.project_id !== null) {
      // project_id is informational; ownership is enforced by the server.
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

  async #call(method, route, { body = null, signal = undefined, timeoutMs = 15000 } = {}) {
    if (!this.descriptor) {
      const error = bridgeError('control_unavailable', `Conductor control plane is unavailable (${this.descriptorError ?? 'unknown'})`,
        { status: 503, retryable: true, details: { discovery: this.descriptorError } });
      this.health.set('control_plane', 'disabled', { reason: error.message });
      throw error;
    }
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
      if (error?.code && ![undefined].includes(error.code) && typeof error.code === 'string' && !error.code.startsWith('ERR_')) throw error;
      this.health.set('control_plane', 'blocked', { reason: describeError(error) });
      throw bridgeError('control_unavailable', `control call ${route} failed: ${describeError(error)}`,
        { status: 503, retryable: true, details: { route } });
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
    const payload = this.identity.registerPayload({
      capabilities,
      mode,
      project_path: this.project,
      owner: { pid: owner.pid, process_started_at: owner.process_started_at, lock_owner: owner.lock_owner },
    });
    const result = await this.#call('POST', '/api/bridge/v1/register', {
      body: this.envelope({ type: 'register', payload }),
    });
    this.connection = {
      connection_id: result.connection_id ?? null,
      accepted_version: result.accepted_version ?? null,
      accepted_capabilities: Array.isArray(result.accepted_capabilities) ? result.accepted_capabilities : [],
      heartbeat_seconds: Number.isFinite(result.heartbeat_seconds) ? result.heartbeat_seconds : 2,
      stale_after_seconds: Number.isFinite(result.stale_after_seconds) ? result.stale_after_seconds : 10,
      server_instance_id: result.server_instance_id ?? null,
      registered_at: nowSec(),
    };
    this.capabilities = this.connection.accepted_capabilities;
    this.health.set('control_plane', 'ok', { registered: true, accepted_version: this.connection.accepted_version,
      accepted_capabilities: this.connection.accepted_capabilities });
    return this.connection;
  }

  /** Publish one snapshot atomically; the server echoes the revision it kept. */
  async publishSnapshot(kind, payload) {
    if (!this.connection) throw bridgeError('control_unavailable', 'not registered with the control plane', { status: 503 });
    const body = this.envelope({ type: kind, payload });
    const bytes = Buffer.byteLength(JSON.stringify(body));
    const limit = kind === 'catalog.snapshot' || kind === 'sessions.snapshot' ? LIMITS.snapshot_bytes : LIMITS.envelope_bytes;
    if (bytes > limit) throw bridgeError('invalid_args', `${kind} exceeds ${limit} bytes`, { status: 413, details: { bytes, limit } });
    return await this.#call('POST', '/api/bridge/v1/snapshots', { body });
  }

  /** Flush outbox batches; only a contiguous ack_seq clears entries. */
  async flushEvents() {
    if (!this.connection) return { sent: 0, acked_seq: 0 };
    await this.outbox.load();
    let sent = 0;
    for (const batch of this.outbox.batches()) {
      if (this.stopped) break;
      const started = nowSec();
      const body = this.envelope({ type: 'events.batch', payload: { events: batch } });
      const result = await this.#call('POST', '/api/bridge/v1/events/batch', { body });
      sent += batch.length;
      const ack = Number(result.ack_seq);
      if (Number.isSafeInteger(ack)) await this.outbox.acknowledge(ack);
      if (started - nowSec() > 5) break;
      if (Number.isFinite(result.gap_from)) this.logger.warn(`conductor-dsh outbox: server reports a gap from ${result.gap_from}`);
    }
    return { sent, acked_seq: this.outbox.ackedSeq };
  }

  /**
   * Long-poll for commands addressed to this instance. Every command is
   * persisted by the core; a duplicate command_id returns its existing receipt.
   */
  async pollCommands({ waitSeconds = LIMITS.command_poll_seconds, onCommand, signal }) {
    if (!this.connection) return { commands: 0 };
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
        status: result.status,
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
