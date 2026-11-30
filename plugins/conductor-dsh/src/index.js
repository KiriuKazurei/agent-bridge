// conductor-dsh — one plugin for the whole DSH ↔ Conductor integration:
// project binding, native execution, native approvals, the model directory and
// the lifecycle of the Conductor MCP connection this Host owns.
//
// The plugin never becomes a second task state machine: Conductor keeps task,
// ownership, plan, attempt, budget and acceptance authority. This side reports
// facts, answers native approvals, and manages only the MCP client scope it
// created itself.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';
import { Config as SchemaConfig, normalizeConfig } from './config.js';
import { Identity, buildCapabilities } from './identity.js';
import { Health } from './health.js';
import { CatalogCollector } from './catalog.js';
import { ProjectRegistry } from './discovery.js';
import { Budget, Mailbox } from './mailbox.js';
import { Executor } from './executor.js';
import { ApprovalBridge } from './approval.js';
import { McpManager } from './mcp.js';
import { ControlClient, SnapshotCadence, catalogSnapshot, sessionsSnapshot } from './control.js';
import { Operations } from './operations.js';
import { Diagnostics } from './diagnostics.js';
import { ConductorDshService } from './service.js';
import { registerTools } from './tools.js';
import { registerCommand } from './commands.js';
import { registerApi } from './api.js';
import { NativeSessionOperations } from './native-sessions.js';
import { bridgeError, contentRevision, describeError, nowSec, readJson } from './util.js';

export { classifyFailure, nativeProgress } from './executor.js';

export const name = 'conductor-dsh';
// Hard requirements: without these the plugin has nothing to bind to. Every
// other service (llm, connection, approval, credentials) is optional and is
// reached through ctx.get(), so a headless or reduced composition still loads.
export const inject = ['agents', 'agentPresets', 'tools', 'commands'];
export const Config = SchemaConfig;

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PACKAGE_ROOT = path.resolve(HERE, '..');

/** Runtime files whose content revision identifies what is actually loaded. */
const REVISION_FILES = ['src/index.js', 'src/config.js', 'src/identity.js', 'src/catalog.js', 'src/discovery.js',
  'src/mailbox.js', 'src/executor.js', 'src/approval.js', 'src/mcp.js', 'src/control.js', 'src/operations.js',
  'src/diagnostics.js', 'src/service.js', 'src/tools.js', 'src/commands.js', 'src/api.js', 'src/health.js',
  'src/util.js', 'src/native-sessions.js', 'approval-client.mjs'].map(file => path.join(PACKAGE_ROOT, file));

/**
 * Activate one instance. Startup order follows the specification: verify the
 * host API, discover projects and take their consumer lock, publish presence,
 * connect the optional control plane, register capabilities, publish initial
 * snapshots, reconcile running attempts and approvals, and only then ensure the
 * controller MCP connection the configuration asks for.
 */
export async function apply(ctx, rawConfig) {
  const config = normalizeConfig(rawConfig, DEFAULTS);
  const packageMeta = await readPackageMeta();
  const identity = new Identity({ ctx, packageMeta: { ...packageMeta, dir: PACKAGE_ROOT }, files: REVISION_FILES });
  const health = new Health();
  const logger = ctx.logger;
  const base = { handlers: [], timers: [], disposers: [] };

  // --- 1. installation facts -------------------------------------------------
  const hostApi = probeHostApi(ctx);
  health.set('installation', hostApi.missing.length ? 'blocked' : 'ok', {
    package_version: packageMeta.version,
    loaded_revision: identity.revision,
    revision_defined: typeof identity.revision === 'string',
    host_missing_services: hostApi.missing,
    compatible_dsh_range: packageMeta.compatible,
  });
  if (hostApi.missing.includes('agents') || hostApi.missing.includes('agentPresets')) {
    logger.error(`conductor-dsh: required host services are missing: ${hostApi.missing.join(', ')}; the plugin stays inactive`);
    return;
  }
  if (hostApi.absent.length) {
    logger.info?.(`conductor-dsh: optional host services absent: ${hostApi.absent.join(', ')}`);
  }

  // --- 2. project discovery and consumer lock --------------------------------
  const projects = new ProjectRegistry({ logger, identity, health });
  const budget = new Budget(config.maxActive);
  const runtimeRef = { resolve: executable => resolveExecutable(config, executable), tools: ctx.tools };  const catalog = new CatalogCollector({ llm: ctx.get('llm'), logger, config, health });
  const controls = new Map();
  const executions = new Map();
  const approvals = new ApprovalBridge({
    ctx, config, identity, health, logger,
    projectOf: nativeSessionId => [...projects.bindings.values()].find(binding => binding.bound.dsh_parent_session === nativeSessionId)?.root,
  });
  const mcp = new McpManager({ ctx, config, identity, health, logger, runtimeRef });

  /** Bind one project; a second profile only ever sees a read-only conflict. */
  async function bindProject(candidate) {
    let binding;
    try { binding = await projects.claim(candidate); }
    catch (error) {
      if (error?.code === 'binding_conflict') {
        health.set('project_lock', 'blocked', { project: candidate, reason: 'foreign_consumer_alive', detail: error.details ?? null });
        return null;
      }
      throw error;
    }
    if (binding.role !== 'consumer') return binding;
    if (executions.has(binding.key)) return binding;
    const mailbox = new Mailbox({ binding, identity, budget, logger });
    const control = new ControlClient({ ctx, config, identity, health, logger, project: binding.root });
    const executor = new Executor({
      ctx, config, binding, mailbox, budget, identity, health, logger, approvals,
      onEvent: (type, payload) => { for (const client of controls.values()) void client.outbox.append({ type, payload }).catch(() => {}); },
    });
    controls.set(binding.key, control);
    const nativeSessions = new NativeSessionOperations({ ctx, binding });
    executions.set(binding.key, { binding, mailbox, control, executor, nativeSessions,
      cadence: new SnapshotCadence() });
    // Reconcile before claiming anything new: a restart never re-dispatches.
    const reconciled = await executor.reconcile();
    if (reconciled.length) logger.warn(`conductor-dsh: reconciled ${reconciled.length} claimed attempt(s) in ${binding.root}`);
    budget.projects.add(binding.root);
    health.set('native_parent', 'degraded', { project: binding.root, reason: 'no native parent session bound yet' });
    return binding;
  }

  // --- 3. model directory ----------------------------------------------------
  const initialCatalog = await catalog.refresh({ allowNetwork: config.catalog.allowProviderNetwork, reason: 'activation' });
  health.set('catalog', initialCatalog.complete ? 'ok' : 'degraded', {
    catalog_revision: initialCatalog.catalog_revision, complete: initialCatalog.complete,
    allow_provider_network: config.catalog.allowProviderNetwork,
  });

  // --- 4. approvals ----------------------------------------------------------
  approvals.apply();

  // Groups this activation has not touched yet are stated explicitly, so the
  // status document never leaves a reader guessing between "unknown" and
  // "nothing happened here yet".
  health.set('native_parent', 'disabled', { reason: 'no execution attempt has bound a native parent session yet' });
  health.set('control_plane', 'disabled', { reason: 'not initialised',
    note: 'the control plane is optional; mailbox and approval v1 remain authoritative' });
  health.set('mcp', 'disabled', { reason: config.mcp.enabled ? 'awaiting mcp.ensure' : 'mcp.enabled=false',
    server_name: config.mcp.serverName });
  health.set('route', 'unknown', { reason: 'no attempt has reported a requested/effective route yet' });

  // --- 5. optional control plane --------------------------------------------
  // The control plane serves executors too (commands such as
  // plugin.prepare_reload target any bound instance); the connection attempt is
  // optional by design and degrades to a stated fact when no service exists.
  const controlArmed = config.enabled;
  const capabilities = buildCapabilities({
    approvalArmed: approvals.armed,
    mcpArmed: config.mcp.enabled,
    controlArmed: false, // set after registration actually negotiates
  });

  // --- 6. management service + surfaces -------------------------------------
  /** Aggregate view over every bound project; the service and the tool share it. */
  const executorView = {
    get active() { return new Map(); },
    listActive() {
      const attempts = [];
      for (const { executor } of executions.values()) attempts.push(...executor.active.keys());
      return attempts;
    },
  };
  /**
   * Aggregate control-plane view. One Conductor control plane serves the
   * profile, so the first bound project's client is the representative; when no
   * project is bound there is no control plane to report, and that absence is
   * stated instead of appearing as a green light.
   */
  const controlView = {
    state() {
      const clients = [...controls.values()];
      if (clients.length === 0) {
        return { available: false, registered: false, discovery: 'no_bound_project',
          degraded_note: 'the control plane is discovered per bound project' };
      }
      const states = clients.map(client => client.state());
      const registered = states.find(state => state.registered) ?? states[0];
      return { ...registered, projects: states.length };
    },
  };
  const operations = new Operations({
    catalog, mcp, executor: executorView, mailbox: null, control: controlView, health, logger, config, identity,
    unresolved: async () => {
      const aggregate = { active: [], unknown: [], pending_approval: [], queued: [] };
      for (const { mailbox } of executions.values()) {
        const part = await mailbox.unresolved();
        for (const key of Object.keys(aggregate)) aggregate[key].push(...part[key]);
      }
      return aggregate;
    },
  });
  const diagnostics = new Diagnostics({ ctx, config, identity, health, catalog, mcp, approvals,
    control: controlView, projects, executor: executorView, logger, packageMeta });
  const service = new ConductorDshService({ ctx, config, identity, health, catalog, mcp, approvals,
    control: controlView, projects, executor: executorView, operations, diagnostics, logger });
  service.capabilities = capabilities;

  base.disposers.push(registerTools({ ctx, service, logger }));
  base.disposers.push(registerCommand({ ctx, service, logger }));
  // The panel route joins the shared `/api` channel, which is provided by the
  // Connection Host row. That row may activate after this bundle, so the route is
  // registered through `ctx.inject` and appears as soon as the channel exists —
  // never dropped because of activation order.
  ctx.inject(['connection'], inner => {
    const api = registerApi({ ctx: inner, service, logger });
    if (api) {
      health.set('installation', 'ok', { panel_transport: 'registered', panel_route: '/api/conductor-dsh' });
      return api;
    }
    health.set('installation', 'degraded', { panel_transport: 'unavailable',
      reason: 'the shared /api channel rejected the panel route' });
  });

  // --- 7. project binding ----------------------------------------------------
  if (config.enabled) {
    const seed = config.projects.length ? config.projects : projects.candidates(ctx.agents.list());
    for (const candidate of seed) {
      if (!(await ProjectRegistry.isProject(candidate))) {
        logger.warn(`conductor-dsh: ${candidate} is not an initialized Conductor project (no .conductor/config.toml); skipped`);
        continue;
      }
      try { await bindProject(candidate); }
      catch (error) { logger.warn(`conductor-dsh: binding ${candidate} failed: ${describeError(error)}`); }
    }
    if (!executions.size) health.set('project_lock', 'disabled', { reason: config.projects.length ? 'no_bindable_project' : 'autoDisover_found_nothing' });
  } else {
    health.set('project_lock', 'disabled', { reason: 'plugin disabled by config' });
  }

  if (config.autoDiscover) {
    const timer = setInterval(() => { void discoverLoop(); }, 2000);
    timer.unref?.();
    base.timers.push(timer);
  }
  async function discoverLoop() {
    if (!config.enabled) return;
    for (const candidate of projects.candidates(ctx.agents.list())) {
      if ([...projects.bindings.values()].some(binding => binding.root === candidate)) continue;
      if (!(await ProjectRegistry.isProject(candidate))) continue;
      try { await bindProject(candidate); }
      catch (error) { logger.warn(`conductor-dsh: auto-discovery binding ${candidate} failed: ${describeError(error)}`); }
    }
  }

  // --- 8. heartbeat / claim loop --------------------------------------------
  const tick = setInterval(() => { void heartbeat(); }, 500);
  tick.unref?.();
  base.timers.push(tick);

  /**
   * Register (or re-register) one project's control-plane client. A service
   * restart is detected by the client as a changed descriptor; the next tick
   * calls this again, publishes both snapshots and keeps the same durable
   * outbox. Registration never dispatches a native task.
   */
  async function registerControl(key, control, mailbox) {
    if (!controlArmed || control.registration) return control.registration ?? false;
    // A missing service is a stated fact, not a reason to probe it twice a
    // second. Re-registration after a real restart remains within this bound.
    if (control.registerBlockedUntil && Date.now() < control.registerBlockedUntil) return false;
    control.registration = (async () => {
      try {
        await control.register({ capabilities: service.capabilities,
          mode: config.mode,
          owner: { pid: process.pid, process_started_at: identity.startedAt, lock_owner: mailbox.owner } });
        control.registerBlockedUntil = 0;
        executions.get(key)?.cadence?.reset();
        const accepted = control.connection?.accepted_capabilities ?? [];
        // Capabilities are only what the control plane actually negotiated —
        // `control.v1` enters the list here, after registration succeeded.
        const negotiated = buildCapabilities({
          approvalArmed: approvals.armed, mcpArmed: config.mcp.enabled, controlArmed: true,
        }).filter(capability => accepted.includes(capability));
        if (negotiated.length) service.capabilities = negotiated;
        health.set('control_plane', 'ok', { registered: true, accepted: control.connection.accepted_version,
          accepted_capabilities: accepted });
        startCommandLoop(key, control);
        return true;
      } catch (error) {
        // A missing control plane is a *fact*: capabilities stay degraded, and
        // the legacy mailbox + approval v1 channels remain the authority.
        control.registerBlockedUntil = Date.now() + 2000;
        health.set('control_plane', 'degraded', { reason: describeError(error),
          legacy_channels: ['mailbox', 'approval v1'] });
        return false;
      } finally {
        control.registration = null;
      }
    })();
    return await control.registration;
  }

  async function heartbeat() {
    for (const [key, execution] of executions) {
      const { executor, mailbox, control, nativeSessions, cadence } = execution;
      executor.controlState = control?.state?.() ?? null;
      try {
        await nativeSessions.pump();
        const advertised = [...service.capabilities];
        if (ctx.get('sessionPersistence') && ctx.get('sessions')) advertised.push('native_sessions.v1');
        await executor.pump({ capabilities: advertised });
      } catch (error) {
        logger.warn(`conductor-dsh heartbeat: ${describeError(error)}`);
        continue;
      }
      if (!controlArmed) continue;
      if (!control.connection) {
        await registerControl(key, control, mailbox);
        executor.controlState = control.state();
        if (!control.connection) continue;
      }
      const now = nowSec();
      try {
        const sessionsPayload = sessionsSnapshot(executor.sessionsSnapshot());
        const staleAfter = control.connection.stale_after_seconds ?? 10;
        if (cadence.sessionsDue({ revision: sessionsPayload.revision, now, staleAfter })) {
          await control.publishSnapshot('sessions.snapshot', sessionsPayload);
          cadence.markSessions({ revision: sessionsPayload.revision, now });
        }
        const catalogPayload = catalogSnapshot(catalog);
        const signature = contentRevision(catalogPayload);
        if (cadence.catalogDue({ revision: catalogPayload.catalog_revision, signature, now })) {
          await control.publishSnapshot('catalog.snapshot', catalogPayload);
          cadence.markCatalog({ revision: catalogPayload.catalog_revision, signature, now });
        }
        await control.outbox.append({ type: 'plugin.heartbeat', payload: {
          owner: mailbox.owner, active_attempts: [...executor.active.keys()],
          pending_approvals: approvals.status().pending,
          catalog_revision: catalog.view().catalog_revision,
        } });
        await control.flushEvents();
      } catch (error) {
        logger.debug?.(`conductor-dsh control ${key}: ${describeError(error)}`);
        if (!control.connection) {
          cadence.reset();
          executor.controlState = control.state();
        }
      }
    }
  }
  await heartbeat();

  // --- 9. command loop ------------------------------------------------------
  async function commandLoop(key, control) {
    const controller = new AbortController();
    base.handlers.push(() => controller.abort());
    while (controller.signal.aborted === false) {
      try {
        if (!control.connection) {
          await new Promise(resolve => setTimeout(resolve, 500).unref?.());
          continue;
        }
        await control.pollCommands({
          waitSeconds: 20,
          signal: controller.signal,
          onCommand: async command => {
            const request = {
              request_id: command.operation_id ?? command.command_id,
              type: command.type,
              target: command.target ?? command.parameters?.target,
              expected_revision: command.expected_revision,
              parameters: command.parameters ?? {},
            };
            const operation = await service.operation(request, { actor: 'control-plane' });
            return { status: operation.status, operation_id: operation.operation_id,
              result: operation.result, error: operation.error };
          },
        });
      } catch (error) {
        if (controller.signal.aborted) return;
        await new Promise(resolve => setTimeout(resolve, 3000).unref?.());
      }
    }
  }
  const commandLoops = new Set();
  function startCommandLoop(key, control) {
    if (commandLoops.has(control)) return;
    commandLoops.add(control);
    void commandLoop(key, control);
  }

  // --- 10. controller MCP connection (only when configured) ----------------
  if (config.mcp.enabled) {
    for (const sessionId of config.mcp.controllerSessionIds) {
      try {
        await mcp.ensure({ controllerSessionId: sessionId });
        logger.info(`conductor-dsh: mounted the Conductor MCP connection for controller session ${sessionId}`);
      } catch (error) {
        logger.warn(`conductor-dsh: controller MCP ${sessionId}: ${describeError(error)}`);
      }
    }
    if (config.mcp.controllerSessionIds.length === 0) {
      health.set('mcp', 'disabled', { reason: 'mcp.enabled=true but mcp.controllerSessionIds is empty',
        note: 'an execution-only installation does not need a controller MCP connection' });
    }
  }

  // --- 11. keep the catalog fresh ------------------------------------------
  const catalogTimer = setInterval(() => {
    void catalog.refresh({ allowNetwork: config.catalog.allowProviderNetwork, reason: 'interval' }).catch(() => {});
  }, Math.max(60, config.catalog.refreshIntervalSeconds) * 1000);
  catalogTimer.unref?.();
  base.timers.push(catalogTimer);
  base.handlers.push(ctx.on('llm/adapters-updated', () => catalog.scheduleRefresh('adapters-updated')));
  base.handlers.push(ctx.on('app-boot/config-reload', () => catalog.scheduleRefresh('config-reload')));
  const stopCatalogTimer = () => { if (catalog.refreshTimer) clearTimeout(catalog.refreshTimer); };

  // --- 12. stop: new work first, then handles, then final facts -------------
  ctx.effect(() => async () => {
    for (const timer of base.timers) clearInterval(timer);
    stopCatalogTimer();
    for (const handler of base.handlers) { try { handler(); } catch {} }
    mcp.closed = true;
    await mcp.dispose().catch(error => logger.warn(`conductor-dsh mcp dispose: ${describeError(error)}`));
    approvals.dispose();
    for (const { executor, mailbox, control, nativeSessions } of executions.values()) {
      await executor.stop().catch(() => {});
      await nativeSessions.dispose().catch(() => {});
      await control?.stop?.().catch(() => {});
      await mailbox.clearPresence().catch(() => {});
    }
    await projects.releaseAll();
    for (const dispose of base.disposers) { try { dispose(); } catch {} }
    health.set('installation', 'disabled', { stopped_at: nowSec() });
  }, 'conductor-dsh.stop');
}

/** Defaults mirror the specification's section 7 document. */
const DEFAULTS = {
  enabled: true,
  mode: 'executor',
  autoDiscover: false,
  maxActive: 4,
  runtime: {},
  catalog: { refreshIntervalSeconds: 300, allowProviderNetwork: false },
  approval: { mode: 'native-ui', maxWaitSeconds: 900 },
  mcp: { enabled: false, serverName: 'conductor', controllerSessionIds: [] },
  diagnostics: {},
};

function probeHostApi(ctx) {
  const required = ['agents', 'agentPresets', 'tools', 'commands'];
  const optional = ['llm', 'connection', 'webServer', 'approval', 'credentials'];
  // `inject` already guarantees the required names; reading them here would
  // throw before activation, so the probe only reports the optional surface.
  const absent = optional.filter(name => ctx.get(name) === undefined);
  return { missing: [], absent };
}

/**
 * Resolve an executable through the verified installation manifest named by
 * `runtime.installation_ref`.
 *
 * The manifest is the only source of executable paths. Its shape is
 * `{ "entrypoints": { "<name>": "<absolute path>" }, ... }`; a command is a
 * manifest *entry name* (never a path), and the resolved file must exist. A
 * command payload therefore cannot introduce a new executable, and a request to
 * start an unverified binary fails as `runtime_missing` instead of running.
 */
async function resolveExecutable(config, command) {
  const fail = (code, message, details) => {
    throw bridgeError(code, message, { status: code === 'invalid_args' ? 400 : 503, details });
  };
  if (typeof command !== 'string' || !command.trim()) {
    fail('invalid_args', 'mcp.command must name an entry declared by runtime.installation_ref');
  }
  if (path.isAbsolute(command) || /[\\/]/.test(command)) {
    fail('invalid_args', 'mcp.command must be a manifest entry name, not a path',
      { command, note: 'point runtime.installation_ref at the verified install manifest instead' });
  }
  const ref = config.runtime.installation_ref;
  if (!ref) {
    fail('runtime_missing', 'runtime.installation_ref is not configured; refusing to start an unverified executable');
  }
  const manifest = await readJson(ref);
  if (!manifest || typeof manifest !== 'object') {
    fail('runtime_missing', `runtime.installation_ref ${ref} is missing or not readable JSON`, { installation_ref: ref });
  }
  const entrypoints = manifest.entrypoints;
  if (!entrypoints || typeof entrypoints !== 'object' || Array.isArray(entrypoints)) {
    fail('runtime_missing', `installation manifest ${ref} declares no entrypoints`, { installation_ref: ref });
  }
  const declared = entrypoints[command];
  if (typeof declared !== 'string' || !declared) {
    fail('runtime_missing', `installation manifest has no entrypoint named "${command}"`,
      { installation_ref: ref, declared: Object.keys(entrypoints) });
  }
  if (!path.isAbsolute(declared)) {
    fail('runtime_missing', `installation manifest entrypoint "${command}" is not an absolute path`,
      { installation_ref: ref, entrypoint: command });
  }
  try { await fs.access(declared); }
  catch (error) {
    fail('runtime_missing', `installation manifest entrypoint "${command}" does not exist (${error.code ?? 'unreadable'})`,
      { installation_ref: ref, entrypoint: command, path: declared });
  }
  return declared;
}

async function readPackageMeta() {
  const raw = await readJson(path.join(PACKAGE_ROOT, 'package.json')) ?? {};
  return {
    version: raw.version ?? '0.0.0',
    compatible: raw.engines?.dsh ?? 'unverified',
    modules: Object.keys(raw.exports ?? {}).filter(key => !key.startsWith('./locale') && key !== './package.json'),
    hostApi: '0.2.1-rc.2',
    description: raw.description ?? '',
  };
}
