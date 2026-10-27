// DSH-owned Conductor MCP lifecycle. Three lifecycles stay separate:
//   1. this plugin's own fiber (Loader / HMR),
//   2. Conductor's supervisor + business worker (owned by Conductor),
//   3. this Host's MCP client connection (owned here, via the host client package).
// Only (3) is mounted, stopped, refreshed or reconnected by this module, and it
// records the real disposal handle so `stop` is a fact rather than a hope.
//
// Assembly path (verified against @deepseek-ai/dsh-mcp-client@0.2.1-rc.2):
// createScope(ctx, key) mints a Cordis fiber whose context carries a private
// scope key; the host client's `apply` reserves `serverName` per that scope and
// registers `mcp__<serverName>__*` tools into that scope's layer only. Disposing
// the scope closes the transport and unregisters the tools. Nothing is written to
// the profile and no second MCP stack is implemented.
import { createScope, scopeOf } from '@deepseek-ai/dsh-scope';
import { Config as McpClientConfig, apply as mcpClientApply, inject as mcpClientInject, name as mcpClientName } from '@deepseek-ai/dsh-mcp-client';
import { contentRevision, bridgeError, describeError, nowSec, isLoopbackUrl, redact, DROP_KEYS } from './util.js';

/** The lifecycle vocabulary published for one connection. */
export const MCP_STATES = Object.freeze(['disabled', 'starting', 'ready', 'degraded', 'reconnecting', 'stopping', 'stopped', 'blocked']);

/** Mapping from Cordis fiber state to a coarse progress word (diagnostics only). */
const FIBER_PHASE = ['pending', 'loading', 'active', 'failed', null, 'unloading'];

export class McpManager {
  constructor({ ctx, config, identity, health, logger, runtimeRef }) {
    this.ctx = ctx;
    this.config = config;
    this.identity = identity;
    this.health = health;
    this.logger = logger;
    this.runtimeRef = runtimeRef;
    /** connectionKey -> record */
    this.connections = new Map();
    this.sequence = 0;
    this.closed = false;
  }

  get serverName() { return this.config.mcp.serverName; }

  /**
   * Resolve the launch specification once at activation. Executable paths come
   * only from the verified installation manifest, never from a command payload.
   */
  async resolvedSpec() {
    const mcp = this.config.mcp;
    if (!mcp.enabled) throw bridgeError('capability_unavailable', 'DSH MCP management is disabled (mcp.enabled=false)', { status: 503 });
    if (mcp.transport === 'streamable-http') {
      if (!isLoopbackUrl(mcp.url)) throw bridgeError('invalid_args', 'only a loopback MCP endpoint is accepted', { status: 400 });
      return { transport: 'streamable-http', serverName: mcp.serverName, url: mcp.url,
        headers: this.#resolveRefs(mcp.headerRefs, 'header'), toolCallTimeoutMs: mcp.toolCallTimeoutMs };
    }
    const executable = await this.runtimeRef.resolve(mcp.command);
    return {
      transport: 'stdio', serverName: mcp.serverName, command: executable,
      args: [...mcp.args], env: this.#resolveRefs(mcp.envRefs, 'env'), cwd: mcp.cwd ?? undefined,
      toolCallTimeoutMs: mcp.toolCallTimeoutMs,
    };
  }

  /**
   * Credential references are passed through by name and never resolved or
   * copied into diagnostics. The host MCP client scrubs the ambient parent
   * environment itself; an explicit value would only exist if the deployment
   * wrote one into this profile.
   */
  #resolveRefs(refs, kind) {
    const out = {};
    for (const [key, reference] of Object.entries(refs ?? {})) {
      if (typeof reference !== 'string' || !reference) continue;
      out[key] = reference;
    }
    if (Object.keys(out).length > 0) {
      this.logger.debug?.(`conductor-dsh mcp: ${Object.keys(out).length} ${kind} reference(s) forwarded by name`);
    }
    return out;
  }

  /** Connection keys recorded by this activation. */
  list() {
    return [...this.connections.values()].map(record => this.#view(record));
  }

  #view(record) {
    return {
      connection_key: record.key,
      host: 'dsh',
      profile_id: this.identity.profileId,
      server_name: this.serverName,
      transport: record.spec.transport,
      state: record.state,
      connection_revision: record.revision,
      negotiated_protocol: record.negotiatedProtocol,
      negotiated_protocol_source: 'host-sdk-not-exposed',
      tools_revision: record.toolsRevision,
      tool_count: record.toolCount,
      discovery_completed: record.discoveryCompleted,
      last_success_at: record.lastSuccessAt,
      failure_reason: record.failureReason,
      reconnect_count: record.reconnectCount,
      reconnect_policy_owner: 'host-mcp-client',
      process_identity: record.processIdentity,
      scope_key: record.scopeKey,
      surface: record.surface,
      mounted_at: record.mountedAt,
      controller_session_id: record.controllerSessionId,
      notes: record.notes,
      stale_directory: record.staleDirectory,
    };
  }

  /**
   * Ensure one connection exists. Idempotent: an existing ready/mounted
   * connection is returned instead of a second server process.
   */
  async ensure({ controllerSessionId = null } = {}) {
    if (this.closed) throw bridgeError('plugin_offline', 'the plugin is stopping', { status: 503 });
    if (!this.config.mcp.enabled) {
      this.health.set('mcp', 'disabled', { reason: 'mcp.enabled=false' });
      throw bridgeError('capability_unavailable', 'DSH MCP management is disabled (mcp.enabled=false)', { status: 503 });
    }
    const key = this.#key(controllerSessionId);
    const existing = this.connections.get(key);
    if (existing && ['starting', 'ready', 'degraded', 'reconnecting'].includes(existing.state)) return this.#view(existing);
    let spec;
    try { spec = await this.resolvedSpec(); }
    catch (error) {
      this.health.set('mcp', 'blocked', { reason: describeError(error) });
      throw error;
    }
    return await this.#mount(key, spec, controllerSessionId);
  }

  #key(controllerSessionId) {
    return controllerSessionId ? `conductor-controller-${controllerSessionId}` : 'conductor-parent-scope';
  }

  /**
   * Mount one connection. Two surfaces, per spec section 3.5:
   *
   * - controller mount (`controllerSessionId` given): the host client is loaded
   *   as a plugin fiber of THAT agent's context. The fiber context inherits the
   *   agent's own scope tag, so `mcp__<server>__*` tools land in the agent's
   *   own layer — visible to that controller session only. Execution children
   *   never inherit: their scope chain is `child key → preset generation key`,
   *   which does not pass through the controller agent's key.
   * - private mount (no controllerSessionId): a plugin-owned scope. The tools
   *   are registered but visible to no model; this is the management channel
   *   that must survive a controller reload and carry `conductor_restart`.
   */
  async #mount(key, spec, controllerSessionId) {
    this.sequence += 1;
    const record = {
      key, spec, controllerSessionId,
      surface: controllerSessionId ? 'controller-session' : 'plugin-private',
      state: 'starting', revision: `mcp-conn-${this.sequence}`, negotiatedProtocol: null,
      toolsRevision: null, toolCount: null, discoveryCompleted: false, lastSuccessAt: null,
      failureReason: null, reconnectCount: 0, mountedAt: nowSec(), scopeKey: null, scopeTag: null,
      scope: null, fiber: null, processIdentity: null, staleDirectory: false, notes: [],
    };
    this.connections.set(key, record);
    this.health.set('mcp', 'degraded', { connection_key: key, state: 'starting', transport: spec.transport,
      surface: record.surface });
    try {
      let mountCtx;
      if (controllerSessionId) {
        const agent = this.ctx.agents.get(controllerSessionId);
        if (!agent?.ctx) {
          throw bridgeError('capability_unavailable', `controller session ${controllerSessionId} is not live; start it or fix mcp.controllerSessionIds`,
            { status: 503, details: { controller_session_id: controllerSessionId } });
        }
        mountCtx = agent.ctx;
        record.notes.push(`mounted inside controller session ${controllerSessionId}; tools are visible to that session only`);
      } else {
        const scope = createScope(this.ctx, {});
        record.scope = scope;
        mountCtx = scope.ctx;
        record.notes.push('plugin-private scope: registered for management calls, invisible to every model');
      }
      // A freshly minted plugin object per mount keeps the client's runtime
      // record and its Config validation tied to this instance.
      const plugin = {
        name: mcpClientName,
        inject: mcpClientInject,
        Config: McpClientConfig,
        apply: mcpClientApply,
      };
      const fiber = mountCtx.plugin(plugin, spec);
      record.fiber = fiber;
      // The scope tag of the fiber context is what `tools.schemas(viewerScope)`
      // needs: passing it makes the registry include this mount's own
      // registrations instead of only the global layer.
      const scopeTag = scopeOf(fiber.ctx) ?? null;
      record.scopeTag = scopeTag;
      record.scopeKey = String(scopeTag ?? 'unscoped');
      const previous = this.runtimeRef.tools?.schemas?.() ?? [];
      await Promise.resolve(fiber);
      record.state = 'ready';
      record.discoveryCompleted = true;
      record.lastSuccessAt = nowSec();
      const tools = mountCtx.tools?.schemas?.(scopeTag) ?? [];
      const names = tools
        .map(tool => tool.name)
        .filter(name => typeof name === 'string' && name.startsWith(`mcp__${this.serverName}__`))
        .sort();
      const schemas = tools
        .filter(tool => names.includes(tool.name))
        .map(tool => ({ name: tool.name, description: tool.description, parameters: tool.parameters }));
      record.toolCount = names.length;
      record.toolsRevision = names.length ? contentRevision(schemas) : null;
      record.notes.push(previous.length > 0 ? 'existing tool layer retained' : 'no prior tool generation');
      this.health.set('mcp', 'ok', { connection_key: key, state: 'ready', tool_count: record.toolCount,
        tools_revision: record.toolsRevision, transport: spec.transport, surface: record.surface });
      return this.#view(record);
    } catch (error) {
      record.state = 'blocked';
      record.failureReason = describeError(error);
      record.discoveryCompleted = false;
      record.staleDirectory = true;
      this.health.set('mcp', 'blocked', { connection_key: key, reason: record.failureReason, transport: spec.transport,
        surface: record.surface,
        note: 'connection failed; the host client owns automatic reconnection for an established connection' });
      await this.#disposeRecord(record).catch(() => {});
      throw bridgeError('capability_unavailable', `mounting the Conductor MCP connection failed: ${record.failureReason}`,
        { status: 503, retryable: true, source: 'plugin', details: { connection_key: key } });
    }
  }

  /**
   * Re-discover the tool directory through the host SDK by remounting the
   * client generation in the same scope class. The replacement is atomic from
   * the registry's point of view: the new generation registers its tools only
   * after discovery succeeded, and the old generation is disposed afterwards.
   */
  async refreshTools({ controllerSessionId = null } = {}) {
    const key = this.#key(controllerSessionId);
    const record = this.connections.get(key);
    if (!record) {
      const view = await this.ensure({ controllerSessionId });
      return { ...view, mechanism: 'mount', redistributed: true };
    }
    if (record.state === 'stopped' || record.state === 'disabled') {
      throw bridgeError('capability_unavailable', 'the connection is stopped; ensure it before refreshing tools', { status: 503 });
    }
    const before = record.toolsRevision;
    const next = await this.#remount(record);
    return {
      ...this.#view(next),
      mechanism: 'sdk-client-remount',
      tools_revision_changed: before !== next.toolsRevision,
      previous_tools_revision: before,
      redistributed: true,
    };
  }

  async #remount(record) {
    const spec = record.spec;
    const session = record.controllerSessionId;
    record.state = 'reconnecting';
    this.health.set('mcp', 'degraded', { connection_key: record.key, state: 'reconnecting', reason: 'explicit_refresh' });
    await this.#disposeGeneration(record);
    record.reconnectCount += 1;
    const remounted = await this.#mount(record.key, spec, session);
    return this.connections.get(remounted.connection_key);
  }

  /** Explicit reconnect: release and rebuild this plugin's own client scope. */
  async reconnect({ controllerSessionId = null } = {}) {
    const key = this.#key(controllerSessionId);
    const record = this.connections.get(key);
    if (!record) {
      const view = await this.ensure({ controllerSessionId });
      return { ...view, mechanism: 'mount' };
    }
    const next = await this.#remount(record);
    return { ...this.#view(next), mechanism: 'dispose_and_rebuild' };
  }

  /** Stop this plugin's own connection. Never touches a foreign host's process. */
  async stop({ controllerSessionId = null } = {}) {
    const key = this.#key(controllerSessionId);
    const record = this.connections.get(key);
    if (!record) return { connection_key: key, state: 'stopped', disposed: false, reason: 'no_such_connection' };
    record.state = 'stopping';
    this.health.set('mcp', 'degraded', { connection_key: key, state: 'stopping' });
    const disposed = await this.#disposeGeneration(record);
    record.state = 'stopped';
    record.processIdentity = null;
    this.health.set('mcp', 'disabled', { connection_key: key, state: 'stopped', disposed });
    return { connection_key: key, state: 'stopped', disposed,
      tools_unregistered: disposed, negotiated_protocol: record.negotiatedProtocol };
  }

  async #disposeGeneration(record) {
    const scope = record.scope;
    record.scope = null;
    record.scopeTag = null;
    record.toolCount = null;
    record.toolsRevision = null;
    record.discoveryCompleted = false;
    if (scope) {
      try { await scope.dispose(); return true; }
      catch (error) {
        record.notes.push(`dispose_unconfirmed: ${describeError(error)}`);
        this.logger.warn(`conductor-dsh mcp dispose ${record.key}: ${describeError(error)}`);
        return false;
      }
    }
    // Controller mount: no owned scope — the client fiber lives under the
    // controller agent's context, so quiesce that fiber directly.
    const fiber = record.fiber;
    record.fiber = null;
    if (!fiber) return true;
    try {
      await Promise.resolve(fiber.dispose());
      while (fiber.inertia) await fiber.inertia;
      return true;
    } catch (error) {
      record.notes.push(`dispose_unconfirmed: ${describeError(error)}`);
      this.logger.warn(`conductor-dsh mcp dispose ${record.key}: ${describeError(error)}`);
      return false;
    }
  }

  async #disposeRecord(record) {
    record.state = 'stopping';
    await this.#disposeGeneration(record);
    record.state = 'stopped';
  }

  /** Status without side effects; used by the diagnostic surface and tools. */
  status() {
    return {
      enabled: this.config.mcp.enabled,
      server_name: this.serverName,
      mode: this.config.mode,
      controller_session_ids: this.config.mcp.controllerSessionIds,
      controller_session_ids_ignored: this.config.mcp.controllerSessionIdsIgnored === true,
      connections: this.list(),
      external_hosts: [{
        host: 'codex', management: 'state_only', state: 'awaiting-host',
        reason: 'the plugin can report and request a host MCP reconnect, but only the host can rebuild its own stdio pipe',
      }, {
        host: 'cursor', management: 'state_only', state: 'awaiting-host',
        reason: 'the plugin can report and request a host MCP reconnect, but only the host can rebuild its own stdio pipe',
      }],
      lifecycle_note: 'plugin lifecycle, Conductor supervisor/worker lifecycle and the Host MCP client lifecycle are tracked separately',
    };
  }

  /**
   * Refuse to unmount while work is owned elsewhere: reload preparation is a
   * drain check, never a self-uninstall.
   */
  async prepareReload() {
    const blockers = [];
    for (const record of this.connections.values()) {
      if (['starting', 'ready', 'degraded', 'reconnecting', 'stopping'].includes(record.state)) {
        blockers.push({ kind: 'mcp_connection', connection_key: record.key, state: record.state });
      }
    }
    return blockers;
  }

  async dispose() {
    this.closed = true;
    for (const record of this.connections.values()) await this.#disposeRecord(record).catch(() => {});
    this.connections.clear();
  }
}

/** Snapshot of a connection for an operation receipt. */
export function mcpReceipt(connection) {
  return {
    connection_state: connection.state,
    negotiated_protocol: connection.negotiated_protocol,
    tools_revision: connection.tools_revision,
    tool_count: connection.tool_count,
    discovery_completed: connection.discovery_completed,
    connection_revision: connection.connection_revision,
    stale_directory: connection.stale_directory === true,
    mechanism: connection.mechanism ?? null,
  };
}

export const redactMcpForExport = value => redact(value, { drop: [...DROP_KEYS, 'env', 'headers'] });
