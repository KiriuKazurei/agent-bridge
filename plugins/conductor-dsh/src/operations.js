// Management operations. Each P0 type has its own parameter contract and its
// own receipt; nothing accepts a shell, JS or script string, and an operation
// never runs on the same pipe whose receipt it must return.
import { randomUUID } from 'node:crypto';
import { bridgeError, describeError, nowSec, deepEqual, canonical } from './util.js';

/** The closed set of P0 operation types with their parameter contracts. */
export const OPERATION_TYPES = Object.freeze([
  'catalog.refresh', 'mcp.status', 'mcp.ensure', 'mcp.refresh_tools',
  'mcp.reconnect', 'mcp.stop', 'runtime.restart', 'plugin.prepare_reload',
]);

const CLOSED_EMPTY = new Set(['mcp.status', 'mcp.ensure', 'mcp.refresh_tools', 'mcp.reconnect', 'mcp.stop',
  'runtime.restart', 'plugin.prepare_reload']);

/** Validate one operation payload; unknown keys and types fail closed. */
export function validateOperation(request) {
  if (!request || typeof request !== 'object') throw bridgeError('invalid_args', 'operation must be an object', { status: 400 });
  const { type, target, expected_revision, parameters = {} } = request;
  if (!OPERATION_TYPES.includes(type)) {
    throw bridgeError('capability_unavailable', `operation type "${String(type)}" is not supported`, { status: 422 });
  }
  if (target !== undefined && (typeof target !== 'object' || target === null)) {
    throw bridgeError('invalid_args', 'target must be an object', { status: 400 });
  }
  if (target?.host !== undefined && !['dsh', 'codex', 'cursor'].includes(target.host)) {
    throw bridgeError('invalid_args', 'target.host must be dsh, codex or cursor', { status: 400 });
  }
  // `null` and an omitted field are the same protocol fact (no CAS requested).
  // The control plane may send either spelling for a command whose caller did
  // not observe a revision; both must pass this validator.
  if (expected_revision !== undefined && expected_revision !== null && typeof expected_revision !== 'string') {
    throw bridgeError('invalid_args', 'expected_revision must be a string or null', { status: 400 });
  }
  if (parameters === null || typeof parameters !== 'object' || Array.isArray(parameters)) {
    throw bridgeError('invalid_args', 'parameters must be an object', { status: 400 });
  }
  const keys = Object.keys(parameters);
  if (type === 'catalog.refresh') {
    const allowed = new Set(['provider_ids', 'allow_provider_network']);
    for (const key of keys) if (!allowed.has(key)) throw bridgeError('invalid_args', `catalog.refresh does not accept "${key}"`, { status: 400 });
    if (parameters.provider_ids !== undefined && (!Array.isArray(parameters.provider_ids)
      || parameters.provider_ids.some(item => typeof item !== 'string' || !item))) {
      throw bridgeError('invalid_args', 'provider_ids must be an array of provider identifiers', { status: 400 });
    }
    if (parameters.allow_provider_network !== undefined && typeof parameters.allow_provider_network !== 'boolean') {
      throw bridgeError('invalid_args', 'allow_provider_network must be a boolean', { status: 400 });
    }
  } else if (CLOSED_EMPTY.has(type) && keys.length > 0) {
    throw bridgeError('invalid_args', `${type} takes no parameters`, { status: 400 });
  }
  return {
    type,
    target: target ?? { host: 'dsh', profile_id: null, connection_key: null },
    expected_revision: expected_revision ?? null,
    parameters: type === 'catalog.refresh' ? {
      provider_ids: parameters.provider_ids ?? null,
      allow_provider_network: parameters.allow_provider_network ?? null,
    } : {},
  };
}

/**
 * Idempotent operation store. Same request_id + same normalized content returns
 * the original outcome; the same id with different content is a conflict.
 */
export class OperationLedger {
  constructor({ limit = 200 } = {}) {
    this.records = new Map();
    this.order = [];
    this.limit = limit;
  }

  lookup(requestId) { return this.records.get(requestId); }

  begin({ requestId, operation }) {
    const existing = this.records.get(requestId);
    if (existing) {
      if (!deepEqual(existing.operation, operation)) {
        throw bridgeError('revision_conflict', 'request_id was already used with different content',
          { status: 409, details: { request_id: requestId } });
      }
      return existing;
    }
    const record = {
      operation_id: requestId, request_id: requestId, operation,
      status: 'accepted', submitted_at: nowSec(), updated_at: nowSec(),
      result: null, error: null,
    };
    this.records.set(requestId, record);
    this.order.push(requestId);
    while (this.order.length > this.limit) this.records.delete(this.order.shift());
    return record;
  }

  complete(record, status, { result = null, error = null } = {}) {
    record.status = status;
    record.result = result;
    record.error = error;
    record.updated_at = nowSec();
    return record;
  }
}

/**
 * The one implementation of every management action. Both the agent tool and
 * the human command / panel call these methods, so no authority is duplicated.
 */
export class Operations {
  constructor({ catalog, mcp, executor, mailbox, control, health, logger, config, identity, unresolved }) {
    this.catalog = catalog;
    this.mcp = mcp;
    this.executor = executor;
    this.mailbox = mailbox;
    this.control = control;
    this.health = health;
    this.logger = logger;
    this.config = config;
    this.identity = identity;
    this.unresolved = unresolved;
    this.ledger = new OperationLedger();
  }

  /**
   * Run one validated operation. The caller passes a request_id so a retried
   * call cannot start a second side effect.
   */
  async run({ requestId = null, operation, actor = 'agent' }) {
    const id = requestId ?? `operation-${randomUUID()}`;
    const record = this.ledger.begin({ requestId: id, operation });
    if (['succeeded', 'failed', 'blocked', 'unknown'].includes(record.status)) return this.#view(record);
    this.ledger.complete(record, 'running');
    try {
      const result = await this.#dispatch(operation, actor);
      this.ledger.complete(record, 'succeeded', { result });
      return this.#view(record);
    } catch (error) {
      const code = error?.code ?? 'operation_failed';
      const status = ['not_owner', 'unauthorized', 'capability_unavailable', 'external_host_action_required'].includes(code) ? 'blocked' : 'failed';
      this.ledger.complete(record, status, { error: { code, message: describeError(error), details: error?.details ?? null } });
      return this.#view(record);
    }
  }

  #view(record) {
    return {
      operation_id: record.operation_id,
      request_id: record.request_id,
      type: record.operation.type,
      status: record.status,
      submitted_at: record.submitted_at,
      updated_at: record.updated_at,
      result: record.result,
      error: record.error,
      accepted_means_persisted_only: record.status === 'accepted',
    };
  }

  async #dispatch(operation, actor) {
    const { type, target, parameters } = operation;
    if (target?.host && target.host !== 'dsh') {
      // The plugin can describe and request, never rebuild another host's pipe.
      throw bridgeError('external_host_action_required',
        `${target.host} owns its own MCP client; ask that host to reload its MCP configuration and wait for its acknowledgement`,
        { status: 503, details: { host: target.host, awaiting: 'host_reconnect_ack' } });
    }
    switch (type) {
      case 'catalog.refresh': {
        const allow = parameters.allow_provider_network ?? this.config.catalog.allowProviderNetwork;
        const snapshot = await this.catalog.refresh({
          providers: parameters.provider_ids, allowNetwork: allow, reason: `operation:${actor}`,
        });
        return {
          catalog_revision: snapshot.catalog_revision,
          complete: snapshot.complete,
          provider_count: snapshot.providers.length,
          allow_provider_network: snapshot.allow_provider_network,
          expires_at: snapshot.expires_at,
        };
      }
      case 'mcp.status':
        return this.mcp.status();
      case 'mcp.ensure':
        return await this.mcp.ensure({ controllerSessionId: target?.controller_session_id ?? null });
      case 'mcp.refresh_tools': {
        const connection = await this.mcp.refreshTools({ controllerSessionId: target?.controller_session_id ?? null });
        return {
          connection_state: connection.state, negotiated_protocol: connection.negotiated_protocol,
          tools_revision: connection.tools_revision, tool_count: connection.tool_count,
          discovery_completed: connection.discovery_completed, mechanism: connection.mechanism ?? null,
          tools_revision_changed: connection.tools_revision_changed === true,
        };
      }
      case 'mcp.reconnect': {
        const connection = await this.mcp.reconnect({ controllerSessionId: target?.controller_session_id ?? null });
        return {
          connection_state: connection.state, negotiated_protocol: connection.negotiated_protocol,
          tools_revision: connection.tools_revision, tool_count: connection.tool_count,
          discovery_completed: connection.discovery_completed, mechanism: connection.mechanism ?? null,
        };
      }
      case 'mcp.stop':
        return await this.mcp.stop({ controllerSessionId: target?.controller_session_id ?? null });
      case 'runtime.restart':
        return await this.#runtimeRestart(target);
      case 'plugin.prepare_reload':
        return await this.#prepareReload();
      default:
        throw bridgeError('capability_unavailable', `operation type ${type} is not implemented`, { status: 503 });
    }
  }

  /**
   * Business-worker restart is Conductor's existing supervisor entry. We ask the
   * supervisor and report its receipt; we never restart the process ourselves.
   */
  async #runtimeRestart(target) {
    const key = target?.connection_key ?? null;
    const connection = key ? this.mcp.connections.get(key) : [...this.mcp.connections.values()][0];
    if (!connection || !['ready', 'degraded'].includes(connection.state)) {
      throw bridgeError('capability_unavailable',
        'no live DSH-owned conductor connection is available to carry the restart request', { status: 503 });
    }
    const tool = `mcp__${this.config.mcp.serverName}__conductor_restart`;
    const definition = connection.scope?.ctx.tools?.get?.(tool);
    if (!definition) {
      throw bridgeError('capability_unavailable',
        'conductor_restart is not exposed by this connection; the supervisor may be an older build', { status: 503 });
    }
    const result = await connection.scope.ctx.tools.execute({
      name: tool,
      arguments: { request_id: `restart-${randomUUID()}` },
    });
    return { delegated_to: 'conductor_supervisor', tool, receipt: result?.value ?? null };
  }

  /** Drain check only: we never unload ourselves from inside an operation. */
  async #prepareReload() {
    const drain = await this.unresolved();
    const mcpBlockers = await this.mcp.prepareReload();
    const blockers = [
      ...drain.active.map(attempt => ({ kind: 'active_attempt', attempt_id: attempt })),
      ...drain.unknown.map(attempt => ({ kind: 'unknown_attempt', attempt_id: attempt })),
      ...drain.pending_approval.map(attempt => ({ kind: 'pending_approval', attempt_id: attempt })),
      ...mcpBlockers,
    ];
    this.health.set('installation', blockers.length ? 'degraded' : 'ok', {
      prepare_reload: blockers.length ? 'blocked' : 'drained', blockers: blockers.length,
    });
    return {
      drained: blockers.length === 0,
      blockers,
      counted: { active: drain.active.length, unknown: drain.unknown.length,
        pending_approval: drain.pending_approval.length, queued: drain.queued.length },
      plugin_instance_id: this.identity.instanceId,
      note: 'stopping this plugin cancels its active child tasks; unload only when drained is true',
    };
  }
}
