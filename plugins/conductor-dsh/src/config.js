// Config: the single user-facing settings document (spec section 7) plus the
// migration of the legacy project/autoDiscover/maxActive row. Unknown or hostile
// values fail at activation instead of being silently coerced.
import Schema from '@deepseek-ai/schemastery';
import { bridgeError } from './util.js';

export const SCHEMA_VERSION = 1;

/**
 * The Loader-validated shape. Every field is optional here so an older profile
 * patch (project/autoDiscover/maxActive) still activates; {@link normalizeConfig}
 * then applies defaults and migration. Nested groups deliberately carry no
 * schema-level defaults: omission must stay distinguishable from an explicit
 * value, and normalization owns the defaults in one place.
 */
export const Config = Schema.object({
  schemaVersion: Schema.number(),
  enabled: Schema.boolean(),
  mode: Schema.union(['executor', 'controller', 'hybrid']),
  // Legacy key, migrated to projects[].
  project: Schema.string(),
  projects: Schema.array(Schema.string()),
  autoDiscover: Schema.boolean(),
  maxActive: Schema.number(),
  runtime: Schema.object({
    installation_ref: Schema.string(),
    autoStartOwnedControlService: Schema.boolean(),
  }),
  catalog: Schema.object({
    refreshIntervalSeconds: Schema.number(),
    allowProviderNetwork: Schema.boolean(),
  }),
  approval: Schema.object({
    mode: Schema.union(['native-ui', 'bridge-only']),
    maxWaitSeconds: Schema.number(),
  }),
  mcp: Schema.object({
    enabled: Schema.boolean(),
    serverName: Schema.string(),
    controllerSessionIds: Schema.array(Schema.string()),
    transport: Schema.union(['stdio', 'streamable-http']),
    command: Schema.string(),
    args: Schema.array(Schema.string()),
    cwd: Schema.string(),
    envRefs: Schema.dict(Schema.string()),
    url: Schema.string(),
    headerRefs: Schema.dict(Schema.string()),
    toolCallTimeoutMs: Schema.number(),
  }),
  diagnostics: Schema.object({
    exportDir: Schema.string(),
  }),
});

/**
 * Accepted shapes:
 *   { schemaVersion:1, mode, autoDiscover, projects:[], maxActive, runtime:{},
 *     catalog:{}, approval:{}, mcp:{} }
 * or the legacy { project, autoDiscover, maxActive } which normalizes to
 * { schemaVersion:1, mode:'executor', projects:[project], autoDiscover:false }.
 */
export function normalizeConfig(raw = {}, defaults = {}) {
  const config = structuredClone(raw ?? {});
  const merged = { ...defaults, ...config };
  const legacy = merged.project !== undefined || merged.schemaVersion === undefined;
  const projects = [];
  const push = value => { if (typeof value === 'string' && value.trim() && !projects.includes(value.trim())) projects.push(value.trim()); };
  push(merged.project);
  if (Array.isArray(merged.projects)) merged.projects.forEach(push);
  const normalized = {
    schemaVersion: SCHEMA_VERSION,
    enabled: merged.enabled !== false,
    mode: choose(merged.mode, ['executor', 'controller', 'hybrid'], 'executor', 'mode'),
    projects,
    autoDiscover: merged.autoDiscover === true,
    maxActive: bounded(merged.maxActive, 1, 32, 4, 'maxActive'),
    runtime: {
      installation_ref: text(merged.runtime?.installation_ref, 512, 'runtime.installation_ref'),
      autoStartOwnedControlService: merged.runtime?.autoStartOwnedControlService === true,
    },
    catalog: {
      refreshIntervalSeconds: bounded(merged.catalog?.refreshIntervalSeconds, 60, 86400, 300, 'catalog.refreshIntervalSeconds'),
      allowProviderNetwork: merged.catalog?.allowProviderNetwork === true,
    },
    approval: {
      mode: choose(merged.approval?.mode, ['native-ui', 'bridge-only'], 'native-ui', 'approval.mode'),
      maxWaitSeconds: bounded(merged.approval?.maxWaitSeconds, 30, 900, 900, 'approval.maxWaitSeconds'),
    },
    mcp: {
      enabled: merged.mcp?.enabled === true,
      serverName: identifier(merged.mcp?.serverName ?? 'conductor'),
      controllerSessionIds: (Array.isArray(merged.mcp?.controllerSessionIds) ? merged.mcp.controllerSessionIds : [])
        .map(value => text(value, 128, 'mcp.controllerSessionIds')).filter(Boolean),
      transport: choose(merged.mcp?.transport, ['stdio', 'streamable-http'], 'stdio', 'mcp.transport'),
      command: text(merged.mcp?.command, 1024, 'mcp.command'),
      args: (Array.isArray(merged.mcp?.args) ? merged.mcp.args : []).map(value => text(value, 4096, 'mcp.args')).filter(Boolean),
      cwd: text(merged.mcp?.cwd, 1024, 'mcp.cwd'),
      envRefs: normalizeEnvRefs(merged.mcp?.envRefs),
      url: text(merged.mcp?.url, 2048, 'mcp.url'),
      headerRefs: normalizeEnvRefs(merged.mcp?.headerRefs),
      toolCallTimeoutMs: bounded(merged.mcp?.toolCallTimeoutMs, 1000, 900000, 60000, 'mcp.toolCallTimeoutMs'),
    },
    diagnostics: { exportDir: text(merged.diagnostics?.exportDir, 1024, 'diagnostics.exportDir') },
  };
  normalized.origin = legacy ? 'legacy-migrated' : 'schemaVersion1';
  if (normalized.mcp.enabled && normalized.mcp.transport === 'stdio' && !normalized.mcp.command) {
    throw bridgeError('invalid_args', 'mcp.enabled requires mcp.command (executable) or mcp.url for streamable-http', { status: 400 });
  }
  if (normalized.mcp.enabled && normalized.mcp.transport === 'streamable-http' && !normalized.mcp.url) {
    throw bridgeError('invalid_args', 'mcp.transport=streamable-http requires mcp.url', { status: 400 });
  }
  if (normalized.mode !== 'controller' && normalized.mode !== 'hybrid' && normalized.mcp.controllerSessionIds.length > 0) {
    normalized.mcp.controllerSessionIds = [];
    normalized.mcp.controllerSessionIdsIgnored = true;
  }
  return normalized;
}

function normalizeEnvRefs(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  const out = {};
  for (const [key, item] of Object.entries(value)) {
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) throw bridgeError('invalid_args', `mcp env/header reference name "${key}" is not a valid token`, { status: 400 });
    out[key] = text(item, 512, `mcp.${key}`);
  }
  return out;
}

const text = (value, max, field) => {
  if (value === undefined || value === null || value === '') return undefined;
  if (typeof value !== 'string') throw bridgeError('invalid_args', `${field} must be a string`, { status: 400 });
  const trimmed = value.trim();
  if (trimmed.length > max) throw bridgeError('invalid_args', `${field} exceeds ${max} characters`, { status: 400 });
  return trimmed;
};

function choose(value, allowed, fallback, field) {
  if (value === undefined || value === null || value === '') return fallback;
  if (!allowed.includes(value)) throw bridgeError('invalid_args', `${field} must be one of ${allowed.join(', ')}`, { status: 400 });
  return value;
}

function bounded(value, min, max, fallback, field) {
  if (value === undefined || value === null) return fallback;
  const number = Number(value);
  if (!Number.isFinite(number) || number < min || number > max) throw bridgeError('invalid_args', `${field} must be between ${min} and ${max}`, { status: 400 });
  return number;
}

/** serverName contract from the host MCP client: [A-Za-z0-9_-]{1,32}. */
function identifier(value) {
  const string = String(value ?? '');
  if (!/^[A-Za-z0-9_-]{1,32}$/.test(string)) throw bridgeError('invalid_args', `serverName "${string}" must match [A-Za-z0-9_-]{1,32}`, { status: 400 });
  return string;
}
