// Diagnostics: one redacted snapshot for a human, and one export file.
// Version/revision facts, layered health, the catalog, MCP lifecycle state and
// correlation ids are included. API keys, tokens, prompts, model responses, tool
// arguments/results and complete approval commands are not.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { contentRevision, nowSec, redact, DROP_KEYS, sha256Hex } from './util.js';

export class Diagnostics {
  constructor({ ctx, config, identity, health, catalog, mcp, approvals, control, projects, executor, logger, packageMeta }) {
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
    this.logger = logger;
    this.packageMeta = packageMeta;
  }

  /** The snapshot every surface renders. Pure read; no provider call. */
  snapshot() {
    const health = this.health.snapshot();
    const catalog = this.catalog.view();
    return {
      generated_at: nowSec(),
      identity: this.identity.describe(),
      installation: {
        package_version: this.packageMeta.version,
        loaded_revision: this.identity.revision,
        host_version: this.identity.hostVersion,
        compatible_dsh_range: this.packageMeta.compatible,
        modules: this.packageMeta.modules,
        host_api: this.packageMeta.hostApi,
      },
      config: redact(this.config, { drop: [...DROP_KEYS, 'envRefs', 'headerRefs'] }),
      health,
      projects: this.projects.list(),
      catalog: {
        catalog_revision: catalog.catalog_revision,
        generated_at: catalog.generated_at,
        expires_at: catalog.expires_at,
        age_seconds: catalog.age_seconds,
        stale: catalog.stale,
        complete: catalog.complete,
        allow_provider_network: catalog.allow_provider_network,
        providers: (catalog.providers ?? []).map(provider => ({
          provider_id: provider.provider_id,
          display_name: provider.display_name,
          enabled: provider.enabled,
          auth_state: provider.auth_state,
          error: provider.error,
          complete: provider.complete,
          models: (provider.models ?? []).map(model => ({
            model_id: model?.model_id ?? null,
            display_name: model?.display_name ?? null,
            enabled: model?.enabled ?? null,
            selectable: model?.selectable ?? null,
            capabilities: model?.capabilities ?? null,
            capability_source: model?.capability_source ?? null,
            health: model?.health ?? null,
          })),
        })),
      },
      sessions: this.#sessions(),
      approvals: this.approvals?.status?.() ?? null,
      control_plane: this.control?.state?.() ?? null,
      mcp: this.mcp?.status?.() ?? null,
      routes: {
        cooldowns: health.layers?.route?.detail ?? null,
        note: 'requested and effective routes are published per attempt in .state.json',
      },
      evidence: {
        mailbox: this.projects.list().map(project => path.join(project.project_path, '.conductor', 'dsh')),
        note: 'raw errors remain in <attempt>.error.log; this export never copies them',
      },
      redaction: {
        dropped: ['api keys', 'tokens', 'prompts', 'model responses', 'tool arguments', 'tool results', 'approval command text'],
        policy: 'credential-shaped keys and listed free-text fields are replaced before export',
      },
    };
  }

  #sessions() {
    const list = [];
    for (const agent of this.ctx.agents.list?.() ?? []) {
      const header = agent.session?.header ?? {};
      const cwd = header.cwd ?? null;
      const project = this.projects.list().find(item => item.project_path === cwd);
      const pending = this.approvals?.pendingOf?.(agent.id);
      const state = (pending?.ids.length ?? 0) > 0 ? 'awaiting_approval' : 'unknown';
      list.push({
        session_id: agent.id,
        role: project ? 'execution_parent' : 'other',
        cwd,
        state,
        bindable: Boolean(project),
        blocked_reason: project ? null : 'session cwd is not an initialized Conductor project',
        active_attempt_ids: [],
      });
    }
    return { revision: contentRevision(list), sessions: list };
  }

  /** Write one redacted export; the returned path stays inside the project. */
  async export(projectRoot) {
    const root = projectRoot ?? this.projects.list()[0]?.project_path;
    if (!root) throw Object.assign(new Error('no project to export diagnostics for'), { code: 'binding_conflict', status: 409 });
    const dir = this.config.diagnostics.exportDir ?? path.join(root, '.conductor', 'dsh', 'diagnostics');
    await fs.mkdir(dir, { recursive: true });
    const stamp = new Date().toISOString().replaceAll(':', '-');
    const file = path.join(dir, `conductor-dsh-${this.identity.instanceId.slice(-8)}-${stamp}.json`);
    const payload = this.snapshot();
    const text = JSON.stringify(payload, null, 2);
    await fs.writeFile(file, text, 'utf8');
    this.logger?.info?.(`conductor-dsh diagnostics exported to ${file}`);
    return { path: file, bytes: Buffer.byteLength(text), sha256: sha256Hex(text), generated_at: payload.generated_at };
  }
}
