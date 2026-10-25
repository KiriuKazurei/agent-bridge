// The single management surface. The agent tool, the human `/conductor` command
// and the Web panel all call these methods, so authority and behaviour are
// implemented once (spec section 7 and references/user-actions.md).
import { bridgeError, nowSec, describeError, isLoopbackUrl } from './util.js';
import { validateOperation } from './operations.js';

export class ConductorDshService {
  constructor({ ctx, config, identity, health, catalog, mcp, approvals, control, projects, executor, operations, diagnostics, logger }) {
    this.ctx = ctx;
    this.config = config;
    this.identity = identity;
    this.health = health;
    this.catalog = catalog;
    this.mcp = mcp;
    this.approvals = approvals;
    this.control = control;
    this.projects = projects;
    this.executor = executor;
    this.operations = operations;
    this.diagnostics = diagnostics;
    this.logger = logger;
    this.startedAt = nowSec();
    this.capabilities = [];
    this.mode = config.mode;
  }

  /** Layered status; the panel and tool render the same document. */
  async status() {
    return {
      identity: this.identity.describe(),
      enabled: this.config.enabled,
      mode: this.mode,
      config_origin: this.config.origin,
      capabilities: this.capabilities,
      projects: this.projects.list(),
      health: this.health.snapshot(),
      catalog: summariseCatalog(this.catalog.view()),
      approvals: this.approvals?.status?.() ?? null,
      mcp: this.mcp?.status?.() ?? null,
      control_plane: this.control?.state?.() ?? { available: false, discovery: 'not_initialised' },
      sessions: (await this.diagnostics?.snapshot?.().sessions) ?? null,
      active_attempts: this.executor?.listActive?.() ?? [],
      installed_at: this.startedAt,
      note: 'layered health is reported per group; the roll-up is not itself a fact',
    };
  }

  /** Model directory + freshness. Read-only. */
  async models() {
    return summariseCatalog(this.catalog.view(), true);
  }

  /** Real sessions with roles and bindability; never raw chat titles. */
  async sessions() {
    return this.diagnostics.snapshot().sessions;
  }

  /**
   * Save a project route. P0 refuses a stale or absent catalog instead of
   * silently keeping the previous model, and saving never dispatches a model.
   */
  async saveRoute({ provider, model, reasoning_effort, expected_catalog_revision = null, session_id = null }) {
    if (!provider || !model) throw bridgeError('invalid_args', 'provider and model are required', { status: 400 });
    const validated = this.catalog.assertSelectable({ provider, model, reasoning_effort });
    if (expected_catalog_revision && expected_catalog_revision !== validated.catalog_revision) {
      throw bridgeError('revision_conflict', 'the catalog changed since you read it; refresh and choose again',
        { status: 409, details: { expected: expected_catalog_revision, actual: validated.catalog_revision } });
    }
    const project = this.projects.list().find(item => item.role === 'consumer');
    if (!project) throw bridgeError('binding_conflict', 'no project is bound by this activation', { status: 409 });
    // Route persistence belongs to Conductor: forward the existing configure
    // call over the DSH-owned connection when one exists; never write
    // .conductor/config.toml from here.
    const connection = [...(this.mcp?.connections?.values?.() ?? [])].find(item => item.state === 'ready');
    if (!connection) {
      throw bridgeError('capability_unavailable',
        'conductor_dsh_configure needs a live Conductor connection; ensure the MCP connection first', { status: 503 });
    }
    const tool = `mcp__${this.config.mcp.serverName}__conductor_dsh_configure`;
    const definition = connection.scope?.ctx.tools?.get?.(tool);
    if (!definition) throw bridgeError('capability_unavailable', `${tool} is not offered by this Conductor build`, { status: 503 });
    const args = { provider, model, ...(reasoning_effort === undefined ? {} : { reasoning_effort }) };
    if (session_id) args.session_id = session_id;
    const result = await connection.scope.ctx.tools.execute({ name: tool, arguments: args });
    return {
      persisted_via: 'conductor_dsh_configure', catalog_revision: validated.catalog_revision,
      selected_route: { provider, model, reasoning_effort: reasoning_effort ?? null },
      applies_to: 'future_attempts', receipt: result?.value ?? null,
    };
  }

  /** One management action, shared by tool + command + panel. */
  async operation(request, { actor = 'agent' } = {}) {
    const operation = validateOperation(request);
    return await this.operations.run({ requestId: request?.request_id ?? null, operation, actor });
  }

  async operationGet(operationId) {
    const record = this.operations.ledger.lookup(operationId);
    if (!record) {
      // Reconciling an unknown id never invents an outcome.
      throw bridgeError('operation_unknown', `no operation ${operationId} is recorded by this activation`,
        { status: 422, details: { operation_id: operationId } });
    }
    return {
      operation_id: record.operation_id,
      status: record.status,
      type: record.operation?.type ?? null,
      result: record.result,
      error: record.error,
      submitted_at: record.submitted_at,
      updated_at: record.updated_at,
      accepted_means_persisted_only: record.status === 'accepted',
    };
  }

  /** Redacted diagnostic export. */
  async exportDiagnostics(projectPath = null) {
    return await this.diagnostics.export(projectPath);
  }

  /** Drain check used before any reload/upgrade. */
  async prepareReload() {
    return await this.operation({ type: 'plugin.prepare_reload', parameters: {} }, { actor: 'plugin' });
  }

  /** Refresh the model directory (the only operation that may reach a provider). */
  async refreshCatalog({ provider_ids = null, allow_provider_network = null } = {}) {
    return await this.operation({
      type: 'catalog.refresh',
      parameters: { ...(provider_ids ? { provider_ids } : {}), ...(allow_provider_network === null ? {} : { allow_provider_network }) },
    }, { actor: 'human' });
  }

  /** MCP actions are thin, explicit wrappers for the human command surface. */
  async mcpAction(action, { controller_session_id = null } = {}) {
    const allowed = { status: 'mcp.status', ensure: 'mcp.ensure', refresh: 'mcp.refresh_tools',
      reconnect: 'mcp.reconnect', stop: 'mcp.stop' };
    const type = allowed[action];
    if (!type) throw bridgeError('invalid_args', `unknown mcp action ${String(action)}`, { status: 400 });
    const target = { host: 'dsh', profile_id: this.identity.profileId, connection_key: null };
    if (controller_session_id) target.controller_session_id = controller_session_id;
    return await this.operation({ type, target, parameters: {} }, { actor: 'human' });
  }
}

function summariseCatalog(view, full = false) {
  const providers = (view.providers ?? []).map(provider => ({
    provider_id: provider.provider_id,
    display_name: provider.display_name,
    enabled: provider.enabled,
    auth_state: provider.auth_state,
    error: provider.error ?? null,
    complete: provider.complete ?? null,
    model_count: Array.isArray(provider.models) ? provider.models.length : 0,
    models: full ? provider.models : (provider.models ?? []).map(model => ({
      model_id: model.model_id, display_name: model.display_name, enabled: model.enabled,
      selectable: model.selectable, capabilities: model.capabilities, health: model.health,
    })),
  }));
  return {
    catalog_revision: view.catalog_revision,
    generated_at: view.generated_at,
    expires_at: view.expires_at,
    age_seconds: view.age_seconds,
    stale: view.stale,
    complete: view.complete,
    allow_provider_network: view.allow_provider_network,
    providers,
    note: 'capabilities come only from what the runtime reported; null means unknown, never inferred',
  };
}

/** Human-readable one-liner for a command result. */
export function describeOperation(operation) {
  if (!operation) return 'no operation';
  if (operation.error) return `${operation.type}: ${operation.status} (${operation.error.code}: ${operation.error.message})`;
  const result = operation.result ?? {};
  const parts = [`${operation.type}: ${operation.status}`];
  for (const key of ['catalog_revision', 'complete', 'connection_state', 'tool_count', 'tools_revision',
    'discovery_completed', 'drained', 'state', 'operation_id']) {
    if (result[key] !== undefined && result[key] !== null) parts.push(`${key}=${String(result[key])}`);
  }
  return parts.join(' ');
}
