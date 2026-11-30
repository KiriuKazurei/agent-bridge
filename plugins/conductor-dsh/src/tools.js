// Model-facing management tools. Registered on the plugin context so they are
// available to any session this profile composes; each one calls the same
// service method the human command and the Web panel use.
// Output schemas use the Host's enforced JSON-schema subset: type/properties/
// required (an array at the object level)/additionalProperties/items/enum.
const STATUS_OUTPUT = {
  type: 'object',
  additionalProperties: false,
  required: ['text'],
  properties: {
    text: { type: 'string' },
    json: { type: 'string' },
  },
};

const jsonText = (value, pretty = false) => JSON.stringify(value, null, pretty ? 2 : 0);

/**
 * The Host validates a raw JSON-schema object at the tool boundary. Authoring
 * shorthand (`{ field: { type, required } }`) is convenient to read but is not
 * a schema the model can see; required fields must sit in the object-level
 * `required` array and must not remain inside a property definition.
 */
function schema(fields) {
  const properties = {};
  const required = [];
  for (const [name, definition] of Object.entries(fields ?? {})) {
    const { required: isRequired, ...rest } = definition;
    properties[name] = rest;
    if (isRequired === true) required.push(name);
  }
  return {
    type: 'object',
    additionalProperties: false,
    properties,
    ...(required.length ? { required } : {}),
  };
}

export function registerTools({ ctx, service, logger }) {
  const disposers = [];

  disposers.push(ctx.tools.register({
    name: 'conductor_dsh_status',
    description: 'Report the layered Conductor bridge status for this DSH profile: installation/loaded revision, project consumer lock, native parent session, model catalog freshness, native approvals, control plane, DSH-owned MCP connection and route cooling. Every group is reported separately; the roll-up is not a fact. Read-only: never dispatches a model or a task.',
    parameters: schema({
      include_json: {
        type: 'boolean',
        description: 'Also return the full JSON document as a second field.',
      },
    }),
    output: {
      schema: STATUS_OUTPUT,
      render: (_args, value) => [{ type: 'text', text: value.text }],
    },
    async execute(args) {
      const status = await service.status();
      return {
        text: renderStatus(status),
        ...(args?.include_json === true ? { json: jsonText(status, true) } : {}),
      };
    },
    presentCall: args => ({ card: 'generic', title: 'Conductor bridge status', kind: 'other',
      rawInput: args ?? {} }),
  }));

  disposers.push(ctx.tools.register({
    name: 'conductor_dsh_models',
    description: 'List the model directory this DSH runtime reported for the bound Conductor project, with revision, expiry, per-provider completeness and per-model declared capabilities. Capability fields that the source did not report are null and are never inferred from a model name. Read-only: never runs an inference. The directory read uses the runtime\'s loaded adapters; an adapter whose catalog lives remotely may query its provider during this read — the refresh therefore reports allow_provider_network alongside the revision.',
    parameters: schema({
      refresh: {
        type: 'boolean',
        description: 'Refresh the directory first. Reaching a provider requires allow_provider_network.',
      },
      allow_provider_network: {
        type: 'boolean',
        description: 'Permit this refresh to query providers (default false).',
      },
      provider_ids: {
        type: 'array',
        description: 'Limit a refresh to these provider identifiers.',
        items: { type: 'string' },
      },
    }),
    output: {
      schema: STATUS_OUTPUT,
      render: (_args, value) => [{ type: 'text', text: value.text }],
    },
    async execute(args = {}) {
      if (args.refresh === true) {
        const operation = await service.refreshCatalog({
          provider_ids: Array.isArray(args.provider_ids) ? args.provider_ids : null,
          allow_provider_network: args.allow_provider_network === true,
        });
        if (operation.status !== 'succeeded') {
          return { text: `catalog refresh ${operation.status}: ${operation.error?.code ?? 'unknown'} — ${operation.error?.message ?? ''}` };
        }
      }
      const catalog = await service.models();
      return { text: renderCatalog(catalog) };
    },
    presentCall: () => ({ card: 'generic', title: 'Conductor model directory', kind: 'other', rawInput: {} }),
  }));

  disposers.push(ctx.tools.register({
    name: 'conductor_dsh_bridge_operation',
    description: 'Run one Conductor bridge management operation and return its receipt: catalog.refresh, mcp.status, mcp.ensure, mcp.refresh_tools, mcp.reconnect, mcp.stop, runtime.restart, plugin.prepare_reload. Operations are idempotent per request_id and are executed on this plugin only; a foreign host (Codex/Cursor) answers external_host_action_required because only that host can rebuild its own MCP client. Never accepts a shell, JS or script payload.',
    parameters: schema({
      request_id: {
        type: 'string',
        description: 'Idempotency key for this logical action. Reuse it when retrying; the same id with different content is rejected.',
        required: true,
      },
      type: {
        type: 'string',
        required: true,
        enum: ['catalog.refresh', 'mcp.status', 'mcp.ensure', 'mcp.refresh_tools', 'mcp.reconnect',
          'mcp.stop', 'runtime.restart', 'plugin.prepare_reload'],
        description: 'The operation type.',
      },
      target: {
        type: 'object',
        description: 'Target host. host=dsh acts here; codex/cursor report external_host_action_required.',
        properties: {
          host: { type: 'string', enum: ['dsh', 'codex', 'cursor'] },
          profile_id: { type: 'string' },
          connection_key: { type: 'string' },
        },
      },
      expected_revision: {
        type: 'string',
        description: 'Connection revision you observed; a mismatch is reported instead of acted on.',
      },
      parameters: {
        type: 'object',
        description: 'Type-specific parameters. Only catalog.refresh accepts fields (provider_ids, allow_provider_network); every other type takes {}.',
      },
    }),
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        required: ['text'],
        properties: {
          text: { type: 'string' },
          operation_id: { type: 'string' },
          status: { type: 'string' },
          json: { type: 'string' },
        },
      },
      render: (_args, value) => [{ type: 'text', text: value.text }],
    },
    async execute(args) {
      const operation = await service.operation({
        request_id: args.request_id,
        type: args.type,
        target: args.target,
        expected_revision: args.expected_revision,
        parameters: args.parameters ?? {},
      }, { actor: 'agent' });
      return {
        text: describe(operation),
        operation_id: operation.operation_id,
        status: operation.status,
        json: jsonText(operation),
      };
    },
    presentCall: args => ({ card: 'generic', title: `Conductor ${String(args?.type ?? 'operation')}`,
      kind: 'other', rawInput: { type: args?.type, request_id: args?.request_id } }),
  }));

  disposers.push(ctx.tools.register({
    name: 'conductor_dsh_diagnostic',
    description: 'Export a redacted Conductor bridge diagnostic report (identity, versions, layered health, model directory, sessions, MCP lifecycle, correlation ids). Tokens, API keys, prompts, model responses, tool arguments/results and approval command text are removed. With action=snapshot it only reads and exports nothing.',
    parameters: schema({
      action: {
        type: 'string',
        required: true,
        enum: ['snapshot', 'export'],
        description: 'snapshot reads the report; export writes it under the project.',
      },
      project_path: {
        type: 'string',
        description: 'Project whose .conductor/dsh/diagnostics directory receives the file. Defaults to the bound project.',
      },
    }),
    output: {
      schema: STATUS_OUTPUT,
      render: (_args, value) => [{ type: 'text', text: value.text }],
    },
    async execute(args) {
      if (args.action === 'export') {
        const file = await service.exportDiagnostics(args.project_path ?? null);
        return { text: `diagnostic exported: ${file.path} (${file.bytes} bytes, sha256 ${file.sha256.slice(0, 16)}…)` };
      }
      const snapshot = service.diagnostics.snapshot();
      return { text: renderDiagnostic(snapshot), json: jsonText(snapshot, true) };
    },
    presentCall: args => ({ card: 'generic', title: 'Conductor diagnostics', kind: 'other', rawInput: args ?? {} }),
  }));

  disposers.push(ctx.tools.register({
    name: 'conductor_dsh_route',
    description: 'Validate and save the default model route for future Conductor attempts in the bound project. P0 scope is project_future_attempts: it never dispatches a model, never changes an existing attempt, and refuses a stale catalog or an undeclared reasoning effort instead of picking the closest model.',
    parameters: schema({
      provider: { type: 'string', required: true, description: 'Exact provider ID.' },
      model: { type: 'string', required: true, description: 'Exact model ID.' },
      reasoning_effort: {
        type: 'string',
        description: 'Omit to keep the project setting, or name a native effort the catalog declares.',
      },
      expected_catalog_revision: {
        type: 'string',
        description: 'Catalog revision you read; a mismatch is a revision_conflict.',
      },
      session_id: { type: 'string', description: 'Native parent session to bind, when changing it.' },
    }),
    output: {
      schema: STATUS_OUTPUT,
      render: (_args, value) => [{ type: 'text', text: value.text }],
    },
    async execute(args) {
      try {
        const saved = await service.saveRoute(args);
        return {
          text: `route saved for future attempts: ${saved.selected_route.provider}/${saved.selected_route.model}`
            + ` effort=${String(saved.selected_route.reasoning_effort ?? 'omitted')}`
            + ` catalog_revision=${String(saved.catalog_revision)} (no model was invoked)`,
          json: jsonText(saved),
        };
      } catch (error) {
        return { text: `route not saved: ${error?.code ?? 'error'} — ${error?.message ?? String(error)}` };
      }
    },
    presentCall: args => ({ card: 'generic', title: 'Conductor route', kind: 'other', rawInput: args ?? {} }),
  }));

  logger.debug?.(`conductor-dsh: registered ${disposers.length} management tools`);
  return () => { for (const dispose of disposers) { try { dispose(); } catch {} } };
}

function describe(operation) {
  if (operation.error) {
    return `${operation.type}: ${operation.status} (${operation.error.code}) — ${operation.error.message}`;
  }
  const result = operation.result ?? {};
  const parts = [`${operation.type}: ${operation.status}`];
  for (const key of ['catalog_revision', 'complete', 'provider_count', 'connection_state', 'tool_count',
    'tools_revision', 'discovery_completed', 'drained', 'state', 'disposed', 'mechanism', 'delegated_to']) {
    if (result[key] !== undefined && result[key] !== null) parts.push(`${key}=${String(result[key])}`);
  }
  if (operation.status === 'accepted') parts.push('accepted means persisted, not finished');
  return parts.join(' ');
}

function renderStatus(status) {
  const lines = [];
  lines.push(`conductor-dsh ${status.identity?.plugin_package_version ?? '?'} (revision ${(status.identity?.plugin_loaded_revision ?? '').slice(0, 12)}…, profile ${status.identity?.profile_id ?? '?'}, instance ${(status.identity?.plugin_instance_id ?? '').slice(-8)})`);
  lines.push(`mode=${status.mode} config=${status.config_origin} enabled=${String(status.enabled)} capabilities=${(status.capabilities ?? []).join(',') || '(none)'}`);
  lines.push('layered health (each line is independent; no single green light):');
  for (const [group, layer] of Object.entries(status.health?.layers ?? {})) {
    lines.push(`  - ${group}: ${layer.state}${layer.detail ? ' ' + jsonText(layer.detail) : ''}`);
  }
  const projects = status.projects ?? [];
  lines.push(projects.length
    ? 'projects: ' + projects.map(item => `${item.project_path} [${item.role}${item.conflict ? ', conflict=' + item.conflict : ''}]`).join('; ')
    : 'projects: none bound');
  const catalog = status.catalog ?? {};
  lines.push(`catalog: revision=${String(catalog.catalog_revision)} stale=${String(catalog.stale)} complete=${String(catalog.complete)} providers=${(catalog.providers ?? []).length}`);
  const approvals = status.approvals;
  if (approvals) lines.push(`approval: mode=${approvals.mode} answerer=${approvals.answerer} pending=${approvals.pending} in_flight=${(approvals.in_flight ?? []).length}`);
  const mcp = status.mcp;
  if (mcp) {
    const connections = mcp.connections ?? [];
    lines.push(`mcp: enabled=${String(mcp.enabled)} server=${mcp.server_name} connections=${connections.length}`);
    for (const connection of connections) {
      lines.push(`  - ${connection.connection_key}: ${connection.state} tools=${String(connection.tool_count)} revision=${String(connection.tools_revision)} discovery=${String(connection.discovery_completed)}`);
    }
    const external = (mcp.external_hosts ?? []).map(item => `${item.host}=${item.state}`).join(', ');
    if (external) lines.push(`  external hosts: ${external} (managed by their own host)`);
  }
  const control = status.control_plane;
  if (control) lines.push(`control plane: available=${String(control.available)} discovery=${String(control.discovery)}${control.degraded_note ? ' — ' + control.degraded_note : ''}`);
  const active = status.active_attempts ?? [];
  lines.push(`active attempts: ${active.length ? active.join(', ') : 'none'}`);
  return lines.join('\n');
}

function renderCatalog(catalog) {
  const lines = [`catalog revision=${String(catalog.catalog_revision)} stale=${String(catalog.stale)} complete=${String(catalog.complete)} generated_at=${String(catalog.generated_at)}`];
  if (catalog.note) lines.push(catalog.note);
  for (const provider of catalog.providers ?? []) {
    lines.push(`provider ${provider.provider_id} (${provider.display_name}) enabled=${String(provider.enabled)} auth=${provider.auth_state} complete=${String(provider.complete)} models=${provider.model_count}${provider.error ? ' error=' + provider.error : ''}`);
    for (const model of provider.models ?? []) {
      const caps = model.capabilities ?? {};
      const bits = [
        `context=${String(caps.context_window)}`, `max_output=${String(caps.max_output_tokens)}`,
        `modalities=${caps.input_modalities ? caps.input_modalities.join('|') : 'null'}`,
        `tools=${String(caps.tools)}`, `efforts=${caps.reasoning_efforts ? (caps.reasoning_efforts.length ? caps.reasoning_efforts.join('|') : '[]') : 'null'}`,
      ];
      lines.push(`  - ${model.model_id} (${model.display_name}) selectable=${String(model.selectable)} ${bits.join(' ')}`);
    }
  }
  return lines.join('\n');
}

/**
 * Render the redacted diagnostic document. Its shape differs from the live
 * status document (installation/config/approvals are already sanitized
 * records), so it gets its own renderer instead of being forced through
 * {@link renderStatus}, which reads live-status field names.
 */
function renderDiagnostic(snapshot) {
  const identity = snapshot.identity ?? {};
  const installation = snapshot.installation ?? {};
  const config = snapshot.config ?? {};
  const catalog = snapshot.catalog ?? {};
  const mcp = snapshot.mcp ?? {};
  const lines = [
    `conductor-dsh ${installation.package_version ?? '?'} · revision ${String(installation.loaded_revision ?? '').slice(0, 12)}…`,
    `profile ${identity.profile_id ?? '?'} (${identity.profile_id_source ?? '?'}) · instance ${String(identity.plugin_instance_id ?? '').slice(-8)} · host ${installation.host_version ?? '?'}`,
    `compatible dsh: ${installation.compatible_dsh_range ?? '?'}`,
    `mode=${config.mode ?? '?'} config=${config.origin ?? '?'} enabled=${String(config.enabled)}`,
    '',
    '分层健康（各项独立，不构成单一结论）：',
  ];
  for (const [group, layer] of Object.entries(snapshot.health?.layers ?? {})) {
    lines.push(`  ${group.padEnd(14)} ${layer.state}${layer.detail ? '  ' + JSON.stringify(layer.detail) : ''}`);
  }
  lines.push('', `模型目录：revision=${String(catalog.catalog_revision)} stale=${String(catalog.stale)} complete=${String(catalog.complete)} providers=${(catalog.providers ?? []).length}`);
  for (const provider of catalog.providers ?? []) {
    lines.push(`  ${provider.provider_id} models=${(provider.models ?? []).length}${provider.error ? ' error=' + provider.error : ''}`);
  }
  lines.push('', `MCP：enabled=${String(mcp.enabled)} connections=${(mcp.connections ?? []).length}`);
  for (const connection of mcp.connections ?? []) {
    lines.push(`  ${connection.connection_key}: ${connection.state} tools=${String(connection.tool_count)}`);
  }
  lines.push(`审批：${String(snapshot.approvals?.mode ?? '?')} · 控制面 available=${String(snapshot.control_plane?.available)}`);
  lines.push(`脱敏：${(snapshot.redaction?.dropped ?? []).join(', ')}`);
  return lines.join('\n');
}
