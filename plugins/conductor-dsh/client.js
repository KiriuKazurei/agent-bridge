// Web management panel for conductor-dsh.
//
// Plain browser JavaScript: React comes from the module table, so there is no
// duplicate React and no build step. The panel is one sidebar page that reads
// the layered status and runs the same operations the agent tool and
// `/conductor` run; the Host half answers over the authenticated `/api` route.
//
// Two contracts this file must not drift from:
//   - `ctx.locale.bind(NS)` returns a translate FUNCTION: every string is
//     `t('key')`, never `t.key` (a function's missing property renders as the
//     literal text "undefined").
//   - Theme tokens are the ones `Theme.listTokens` reports for this deployment:
//     bg-layer-1/2, border-l1/l2, label-primary/secondary, state-*-primary,
//     brand-primary. Nothing else is referenced; literals carry the fallback.
window.__ModuleLoader__.load({
  id: 'conductor-dsh',
  factory(require) {
    const React = require('react');
    const h = React.createElement;
    const NS = 'conductor-dsh';
    const API_ROUTE = '/api/conductor-dsh';
    const PANEL_ID = 'conductor-dsh';
    const PANEL_ORDER = 40;

    const zh = {
      nav: 'Conductor',
      title: 'Conductor 桥接',
      intro: '分层健康、模型目录，以及 DSH 自有的 Conductor MCP 连接',
      refresh: '刷新',
      loading: '正在读取…',
      retry: '重试',
      failed: '无法读取桥接状态：',
      health: '分层健康',
      healthNote: '各项独立判断，汇总不是结论',
      rollup: '汇总',
      projects: '项目绑定',
      catalog: '模型目录',
      mcp: 'MCP 连接',
      approvals: '原生审批',
      control: '控制面',
      actions: '管理操作',
      revision: '目录修订',
      freshness: '新鲜度',
      providerCount: '提供方',
      modelCount: '模型',
      mainProject: '主项目',
      worktree: '任务工作区',
      parentSession: '原生父会话',
      controllerChat: '主控聊天',
      role: '角色',
      none: '未绑定',
      coreResolved: '由核心解析',
      noProjects: '尚无已初始化的 Conductor 项目（缺少 .conductor/config.toml）。',
      noConnections: '尚未挂载 DSH 内的 Conductor MCP 连接。',
      externalHosts: '外部宿主（仅报告，进程归其宿主管理）',
      pending: '待审批',
      inFlight: '处理中',
      ctx: '上下文',
      out: '输出',
      efforts: 'effort',
      modalities: '模态',
      unknown: '未知',
      stale: '已过期',
      fresh: '新鲜',
      age: '采集于',
      secondsAgo: '秒前',
      actionCatalog: '刷新目录',
      actionEnsure: '挂载连接',
      actionRefreshTools: '刷新工具',
      actionReconnect: '重连',
      actionStop: '停止',
      actionExport: '导出诊断',
      actionReloadCheck: '排空检查',
      notConfigured: 'mcp.enabled=false：本安装只作执行器，不挂载主控 MCP。',
      details: '详情',
      hide: '收起',
      discovery: '工具发现',
      protocol: '协议版本',
      notExposed: '宿主 SDK 未暴露',
      tools: '工具',
      capabilities: '已协商能力',
      instance: '实例',
      empty: '—',
    };
    const en = {
      nav: 'Conductor',
      title: 'Conductor bridge',
      intro: 'Layered health, the model directory, and the DSH-owned Conductor MCP connection',
      refresh: 'Refresh',
      loading: 'Loading…',
      retry: 'Retry',
      failed: 'The bridge status could not be read: ',
      health: 'Layered health',
      healthNote: 'each tile is an independent judgement; the roll-up is not a conclusion',
      rollup: 'Roll-up',
      projects: 'Project bindings',
      catalog: 'Model directory',
      mcp: 'MCP connections',
      approvals: 'Native approvals',
      control: 'Control plane',
      actions: 'Management',
      revision: 'Catalog revision',
      freshness: 'Freshness',
      providerCount: 'providers',
      modelCount: 'models',
      mainProject: 'Main project',
      worktree: 'Task workspace',
      parentSession: 'Native parent',
      controllerChat: 'Controller chat',
      role: 'Role',
      none: 'not bound',
      coreResolved: 'resolved by the core',
      noProjects: 'No initialized Conductor project yet (missing .conductor/config.toml).',
      noConnections: 'No DSH-owned Conductor MCP connection is mounted.',
      externalHosts: 'External hosts (reported only; their host owns the process)',
      pending: 'Pending',
      inFlight: 'In flight',
      ctx: 'Context',
      out: 'Output',
      efforts: 'effort',
      modalities: 'Modalities',
      unknown: 'unknown',
      stale: 'stale',
      fresh: 'fresh',
      age: 'collected',
      secondsAgo: 's ago',
      actionCatalog: 'Refresh catalog',
      actionEnsure: 'Mount connection',
      actionRefreshTools: 'Refresh tools',
      actionReconnect: 'Reconnect',
      actionStop: 'Stop',
      actionExport: 'Export diagnostics',
      actionReloadCheck: 'Drain check',
      notConfigured: 'mcp.enabled=false: this installation is an executor only and mounts no controller MCP.',
      details: 'Details',
      hide: 'Hide',
      discovery: 'Discovery',
      protocol: 'Protocol',
      notExposed: 'not exposed by the host SDK',
      tools: 'tools',
      capabilities: 'Negotiated capabilities',
      instance: 'Instance',
      empty: '—',
    };

    // Theme tokens are referenced in exactly ONE place: the alias block on
    // `.cdh-root`. Every alias carries a literal fallback, so a renamed token
    // degrades the palette slightly instead of invalidating whole declarations
    // (an invalid var() silently drops the entire rule — the bug that once
    // stripped every card border). All other rules consume only --cdh-* names.
    const CSS = `
.cdh-root {
  --cdh-border: var(--dsw-alias-border-l1, rgba(128, 128, 128, 0.35));
  --cdh-border-strong: var(--dsw-alias-border-l2, rgba(128, 128, 128, 0.55));
  --cdh-surface: var(--dsw-alias-bg-layer-1, rgba(128, 128, 128, 0.06));
  --cdh-surface-2: var(--dsw-alias-bg-layer-2, rgba(128, 128, 128, 0.045));
  --cdh-text: var(--dsw-alias-label-primary, currentColor);
  --cdh-text-dim: var(--dsw-alias-label-secondary, color-mix(in srgb, currentColor 62%, transparent));
  --cdh-ok: var(--dsw-alias-state-success-primary, #4ade80);
  --cdh-warn: var(--dsw-alias-state-warn-primary, #fbbf24);
  --cdh-bad: var(--dsw-alias-state-error-primary, #f87171);
  --cdh-idle: var(--dsw-alias-state-idle-primary, rgba(128, 128, 128, 0.85));
  --cdh-brand: var(--dsw-alias-brand-primary, currentColor);
  box-sizing: border-box; height: 100%; overflow: auto; padding: 0 24px 56px;
  color: var(--cdh-text);
}
.cdh-col { width: 100%; max-width: 920px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }
.cdh-head { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between;
  gap: 16px; padding-top: 30px; }
.cdh-title { margin: 0; font-size: 20px; font-weight: 600; line-height: 28px; }
.cdh-sub { margin: 4px 0 0; font-size: 13px; line-height: 20px; color: var(--cdh-text-dim); }
.cdh-meta { margin: 10px 0 0; display: flex; flex-wrap: wrap; gap: 6px;
  font-size: 11px; line-height: 18px; color: var(--cdh-text-dim); }
.cdh-chip { padding: 1px 8px; border-radius: 999px; border: 1px solid var(--cdh-border); }
.cdh-mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-variant-numeric: tabular-nums; }
.cdh-card { background: var(--cdh-surface); border: 1px solid var(--cdh-border);
  border-radius: 12px; overflow: hidden; }
.cdh-head-pad { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 10px; padding: 12px 16px; border-bottom: 1px solid var(--cdh-border); }
.cdh-cardTitle { font-size: 13px; font-weight: 600; }
.cdh-cardHint { font-size: 12px; line-height: 18px; color: var(--cdh-text-dim); }
.cdh-tiles { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 10px; padding: 12px 16px; }
.cdh-tile { border: 1px solid var(--cdh-border); border-radius: 9px; padding: 10px 12px;
  display: flex; flex-direction: column; gap: 6px; background: var(--cdh-surface-2); }
.cdh-tileHead { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.cdh-tileName { font-size: 12px; color: var(--cdh-text-dim); }
.cdh-tileSummary { font-size: 11px; line-height: 16px; color: var(--cdh-text-dim);
  overflow-wrap: anywhere; }
.cdh-pill { display: inline-flex; align-items: center; gap: 5px; height: 20px; padding: 0 9px;
  border-radius: 999px; font-size: 11px; line-height: 1; white-space: nowrap; }
.cdh-pill::before { content: ''; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.cdh-pill[data-state='ok'] { color: var(--cdh-ok);
  background: color-mix(in srgb, var(--cdh-ok) 12%, transparent); }
.cdh-pill[data-state='degraded'], .cdh-pill[data-state='unknown'],
.cdh-pill[data-state='reconnecting'], .cdh-pill[data-state='starting'] {
  color: var(--cdh-warn); background: color-mix(in srgb, var(--cdh-warn) 12%, transparent); }
.cdh-pill[data-state='blocked'], .cdh-pill[data-state='failed'] {
  color: var(--cdh-bad); background: color-mix(in srgb, var(--cdh-bad) 12%, transparent); }
.cdh-pill[data-state='disabled'], .cdh-pill[data-state='stopped'] {
  color: var(--cdh-idle); background: color-mix(in srgb, var(--cdh-idle) 16%, transparent); }
.cdh-rows { display: flex; flex-direction: column; }
.cdh-row { display: grid; grid-template-columns: minmax(120px, 170px) 1fr auto; align-items: center;
  gap: 12px; padding: 8px 16px; font-size: 13px; line-height: 20px; }
.cdh-row + .cdh-row { border-top: 1px solid color-mix(in srgb, var(--cdh-border) 60%, transparent); }
.cdh-label { color: var(--cdh-text-dim); overflow-wrap: anywhere; }
.cdh-text { overflow-wrap: anywhere; }
.cdh-empty { padding: 14px 16px; font-size: 13px; line-height: 20px; color: var(--cdh-text-dim); }
.cdh-detail { margin: 0 16px 12px; padding: 10px 12px; border-radius: 8px; font-size: 11px; line-height: 16px;
  color: var(--cdh-text-dim); background: var(--cdh-surface-2);
  border: 1px solid var(--cdh-border); overflow-wrap: anywhere; white-space: pre-wrap; }
.cdh-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.cdh-actionsPad { padding: 12px 16px; }
.cdh-button { height: 30px; padding: 0 12px; border-radius: 8px; font-size: 13px; line-height: 1;
  border: 1px solid var(--cdh-border-strong); background: transparent; cursor: pointer;
  color: var(--cdh-text); }
.cdh-button:hover:not(:disabled) { background: color-mix(in srgb, currentColor 7%, transparent); }
.cdh-button:disabled { opacity: 0.45; cursor: default; }
.cdh-primary { background: var(--cdh-brand); border-color: transparent;
  color: var(--dsw-alias-bg-base, #fff); }
.cdh-provider + .cdh-provider { border-top: 1px solid var(--cdh-border); }
.cdh-providerHead { display: flex; align-items: center; gap: 10px; width: 100%; padding: 11px 16px;
  border: 0; background: transparent; cursor: pointer; text-align: left; color: inherit; font: inherit; }
.cdh-providerHead:hover { background: color-mix(in srgb, currentColor 4%, transparent); }
.cdh-providerName { font-size: 13px; font-weight: 600; }
.cdh-providerId { font-size: 11px; color: var(--cdh-text-dim); }
.cdh-spacer { flex: 1; }
.cdh-model { display: grid; grid-template-columns: 1fr auto; gap: 3px 12px; padding: 8px 16px 8px 28px;
  font-size: 12px; line-height: 18px;
  border-top: 1px solid color-mix(in srgb, var(--cdh-border) 50%, transparent); }
.cdh-caps { grid-column: 1 / -1; display: flex; flex-wrap: wrap; gap: 4px 14px;
  color: var(--cdh-text-dim); font-variant-numeric: tabular-nums; }
.cdh-caps b { font-weight: 500; }
.cdh-note { padding: 10px 16px; font-size: 12px; line-height: 18px; color: var(--cdh-text-dim); }
.cdh-notice { padding: 10px 14px; border-radius: 9px; font-size: 13px; line-height: 20px; }
.cdh-notice[data-ok='true'] { color: var(--cdh-ok);
  background: color-mix(in srgb, var(--cdh-ok) 10%, transparent); }
.cdh-notice[data-ok='false'] { color: var(--cdh-bad);
  background: color-mix(in srgb, var(--cdh-bad) 10%, transparent); }
`;

    async function callHost(method, params = {}) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 30_000);
      try {
        const response = await fetch(new URL(API_ROUTE, document.baseURI).href, {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          credentials: 'include',
          body: JSON.stringify({ method, params }),
          signal: controller.signal,
        });
        let body = null;
        try { body = await response.json(); } catch { body = null; }
        if (!response.ok) {
          const message = body?.error?.message;
          throw new Error(typeof message === 'string' ? message : `${method} failed with HTTP ${response.status}`);
        }
        if (!body || body.ok !== true) throw new Error(body?.error?.message ?? `${method} failed`);
        return body.value;
      } finally {
        clearTimeout(timer);
      }
    }

    const shortHash = value => (typeof value === 'string' && value.startsWith('sha256:')
      ? `${value.slice(0, 15)}…` : String(value ?? '—'));
    const stateOf = value => String(value ?? 'unknown');

    function Card({ title, hint, actions, children }) {
      return h('section', { className: 'cdh-card' },
        h('div', { className: 'cdh-head-pad' },
          h('div', null,
            h('div', { className: 'cdh-cardTitle' }, title),
            hint ? h('div', { className: 'cdh-cardHint' }, hint) : null),
          actions ?? null),
        children);
    }

    function Pill({ state }) {
      return h('span', { className: 'cdh-pill', 'data-state': stateOf(state) }, stateOf(state));
    }

    function Row({ label, state, mono = false, children }) {
      return h('div', { className: 'cdh-row' },
        h('span', { className: 'cdh-label' }, label),
        h('span', { className: `cdh-text${mono ? ' cdh-mono' : ''}` }, children),
        state === undefined ? h('span') : h(Pill, { state }));
    }

    /** One health tile: the group, its own state, and a one-line fact summary. */
    function HealthTile({ group, layer, t }) {
      const [open, setOpen] = React.useState(false);
      const detail = layer.detail && Object.keys(layer.detail).length > 0
        ? JSON.stringify(layer.detail) : null;
      const summary = detail && detail.length <= 90 ? detail : null;
      return h('div', { className: 'cdh-tile' },
        h('div', { className: 'cdh-tileHead' },
          h('span', { className: 'cdh-tileName' }, group),
          h(Pill, { state: layer.state })),
        summary
          ? h('div', { className: 'cdh-tileSummary cdh-mono' }, summary)
          : h('div', { className: 'cdh-tileSummary' }, t('empty')),
        detail
          ? h('div', null,
            h('button', {
              className: 'cdh-button', style: { height: 22, padding: '0 8px', fontSize: 11 },
              onClick: () => setOpen(current => !current),
            }, open ? t('hide') : t('details')),
            open ? h('div', { className: 'cdh-detail cdh-mono' }, JSON.stringify(layer.detail, null, 2)) : null)
          : null);
    }

    function ProviderRow({ provider, t }) {
      const [open, setOpen] = React.useState(false);
      const models = provider.models ?? [];
      return h('div', { className: 'cdh-provider' },
        h('button', { className: 'cdh-providerHead', onClick: () => setOpen(current => !current) },
          h('span', { className: 'cdh-providerName' }, provider.display_name ?? provider.provider_id),
          h('span', { className: 'cdh-providerId cdh-mono' }, provider.provider_id),
          h('span', { className: 'cdh-spacer' }),
          provider.error ? h(Pill, { state: 'degraded' }) : null,
          h('span', { className: 'cdh-providerId' }, `${models.length} ${t('modelCount')}`),
          h('span', { className: 'cdh-providerId' }, open ? '▾' : '▸')),
        open
          ? (models.length === 0
            ? h('div', { className: 'cdh-empty' }, provider.error ? provider.error : t('unknown'))
            : models.map(model => h('div', { key: model.model_id, className: 'cdh-model' },
              h('div', { className: 'cdh-modelName' }, model.display_name ?? model.model_id),
              h('div', { className: 'cdh-providerId' },
                model.selectable === false ? 'not selectable' : ''),
              h('div', { className: 'cdh-providerId cdh-mono' }, model.model_id),
              h('div', { className: 'cdh-caps' },
                h('span', null, h('b', null, `${t('ctx')} `),
                  model.capabilities?.context_window == null ? t('unknown') : String(model.capabilities.context_window)),
                h('span', null, h('b', null, `${t('out')} `),
                  model.capabilities?.max_output_tokens == null ? t('unknown') : String(model.capabilities.max_output_tokens)),
                h('span', null, h('b', null, `${t('efforts')} `),
                  model.capabilities?.reasoning_efforts == null
                    ? t('unknown')
                    : (model.capabilities.reasoning_efforts.length === 0
                      ? '[]' : model.capabilities.reasoning_efforts.join(' · '))),
                h('span', null, h('b', null, `${t('modalities')} `),
                  model.capabilities?.input_modalities == null
                    ? t('unknown') : model.capabilities.input_modalities.join(' · '))))))
          : null);
    }

    function Panel({ t }) {
      const [state, setState] = React.useState({ loading: true, error: null, value: null });
      const [busy, setBusy] = React.useState(null);
      const [notice, setNotice] = React.useState(null);

      const load = React.useCallback(async () => {
        setState(previous => ({ ...previous, loading: true, error: null }));
        try {
          const status = await callHost('status');
          const models = await callHost('models');
          setState({ loading: false, error: null, value: { status, models } });
        } catch (error) {
          setState({ loading: false, error: error instanceof Error ? error.message : String(error), value: null });
        }
      }, []);
      React.useEffect(() => { void load(); }, [load]);

      const operate = async (type, parameters = {}) => {
        setBusy(type);
        setNotice(null);
        try {
          const operation = await callHost('operate', {
            request_id: `panel-${type}-${Date.now()}`, type, parameters,
          });
          setNotice({
            ok: operation.status === 'succeeded',
            text: `${operation.type}: ${operation.status}${operation.error ? ` — ${operation.error.code}` : ''}`,
          });
          await load();
        } catch (operationError) {
          setNotice({ ok: false, text: operationError instanceof Error ? operationError.message : String(operationError) });
        } finally { setBusy(null); }
      };

      const exportDiagnostics = async () => {
        setBusy('export');
        setNotice(null);
        try {
          const file = await callHost('diagnostics', { action: 'export' });
          setNotice({ ok: true, text: `diagnostics → ${file.path}` });
        } catch (exportError) {
          setNotice({ ok: false, text: exportError instanceof Error ? exportError.message : String(exportError) });
        } finally { setBusy(null); }
      };

      if (state.loading && !state.value) {
        return h('div', { className: 'cdh-root' }, h('div', { className: 'cdh-col' },
          h('p', { className: 'cdh-sub' }, t('loading'))));
      }
      if (state.error) {
        return h('div', { className: 'cdh-root' }, h('div', { className: 'cdh-col' },
          h(Card, { title: t('title') },
            h('div', { className: 'cdh-empty' }, `${t('failed')} ${state.error}`),
            h('div', { className: 'cdh-actions cdh-actionsPad' },
              h('button', { className: 'cdh-button cdh-primary', onClick: load }, t('retry'))))));
      }

      const status = state.value.status ?? {};
      const catalog = state.value.models ?? status.catalog ?? {};
      const identity = status.identity ?? {};
      const layers = status.health?.layers ?? {};
      const mcp = status.mcp ?? {};
      const connections = mcp.connections ?? [];
      const projects = status.projects ?? [];
      const approvals = status.approvals;
      const control = status.control_plane ?? {};
      const providers = catalog.providers ?? [];
      const totalModels = providers.reduce((sum, provider) => sum + (provider.models ?? []).length, 0);

      return h('div', { className: 'cdh-root' }, h('div', { className: 'cdh-col' },
        h('header', { className: 'cdh-head' },
          h('div', null,
            h('h1', { className: 'cdh-title' }, t('title')),
            h('p', { className: 'cdh-sub' }, t('intro')),
            h('div', { className: 'cdh-meta' },
              h('span', { className: 'cdh-chip cdh-mono' }, `v${identity.plugin_package_version ?? '?'}`),
              h('span', { className: 'cdh-chip cdh-mono' }, shortHash(identity.plugin_loaded_revision)),
              h('span', { className: 'cdh-chip' }, `mode=${status.mode ?? '?'}`),
              h('span', { className: 'cdh-chip' }, `config=${status.config_origin ?? '?'}`),
              h('span', { className: 'cdh-chip cdh-mono' }, `${t('instance')} ${String(identity.plugin_instance_id ?? '').slice(-8)}`))),
          h('div', { className: 'cdh-actions' },
            h('button', { className: 'cdh-button', onClick: load, disabled: state.loading === true }, t('refresh')))),

        notice ? h('div', { className: 'cdh-notice', 'data-ok': String(notice.ok) }, notice.text) : null,

        h(Card, {
          title: t('health'),
          hint: `${t('healthNote')} · ${t('rollup')}=${status.health?.rollup ?? 'unknown'}`,
        }, h('div', { className: 'cdh-tiles' },
          Object.entries(layers).map(([group, layer]) =>
            h(HealthTile, { key: group, group, layer, t })))),

        h(Card, { title: t('projects'), hint: `${projects.length}` },
          projects.length === 0
            ? h('div', { className: 'cdh-empty' }, t('noProjects'))
            : h('div', { className: 'cdh-rows' },
              projects.map(project => [
                h(Row, { key: 'p', label: t('mainProject'), mono: true }, project.project_path),
                h(Row, { key: 'w', label: t('worktree'), mono: true }, project.bound?.task_workspace ?? t('none')),
                h(Row, { key: 's', label: t('parentSession'), mono: true }, project.bound?.dsh_parent_session ?? t('none')),
                h(Row, { key: 'c', label: t('controllerChat'), mono: true },
                  project.bound?.conductor_controller_chat ?? t('coreResolved')),
                h(Row, { key: 'r', label: t('role'), state: project.conflict ? 'blocked' : 'ok' },
                  project.conflict ? `${project.role} · ${project.conflict}` : project.role),
              ]))),

        h(Card, {
          title: t('catalog'),
          hint: `${providers.length} ${t('providerCount')} · ${totalModels} ${t('modelCount')}`,
          actions: h('button', { className: 'cdh-button', disabled: busy !== null,
            onClick: () => void operate('catalog.refresh', { allow_provider_network: false }) }, t('actionCatalog')),
        },
        h('div', { className: 'cdh-rows' },
          h(Row, { label: t('revision'), mono: true }, shortHash(catalog.catalog_revision)),
          h(Row, { label: t('freshness'), state: catalog.stale ? 'degraded' : 'ok' },
            `${catalog.stale ? t('stale') : t('fresh')} · complete=${String(catalog.complete)}`
            + ` · ${t('age')} ${catalog.age_seconds == null ? t('unknown') : `${Math.floor(catalog.age_seconds)}${t('secondsAgo')}`}`),
          h(Row, { label: 'allow_provider_network' }, String(catalog.allow_provider_network ?? false))),
        providers.map(provider => h(ProviderRow, { key: provider.provider_id, provider, t }))),

        h(Card, {
          title: t('mcp'),
          hint: `server=${mcp.server_name ?? 'conductor'} · enabled=${String(mcp.enabled ?? false)}`,
          actions: mcp.enabled
            ? h('div', { className: 'cdh-actions' },
              h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('mcp.ensure') }, t('actionEnsure')),
              h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('mcp.refresh_tools') }, t('actionRefreshTools')),
              h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('mcp.reconnect') }, t('actionReconnect')),
              h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('mcp.stop') }, t('actionStop')))
            : null,
        },
        connections.length === 0
          ? h('div', { className: 'cdh-empty' }, mcp.enabled ? t('noConnections') : t('notConfigured'))
          : h('div', { className: 'cdh-rows' },
            connections.map(connection => [
              h(Row, { key: 'k', label: connection.connection_key, state: connection.state, mono: true },
                `${connection.state} · ${String(connection.tool_count)} ${t('tools')}`),
              h(Row, { key: 'r', label: 'tools_revision', mono: true }, shortHash(connection.tools_revision)),
              h(Row, { key: 'd', label: t('discovery') }, String(connection.discovery_completed)),
              h(Row, { key: 'p', label: t('protocol') }, connection.negotiated_protocol ?? t('notExposed')),
            ])),
        (mcp.external_hosts ?? []).length > 0
          ? h('div', { className: 'cdh-rows' },
            mcp.external_hosts.map(host =>
              h(Row, { key: host.host, label: host.host, state: host.state }, host.management)),
            h('div', { className: 'cdh-note' }, t('externalHosts')))
          : null),

        approvals
          ? h(Card, { title: t('approvals'), hint: `mode=${approvals.mode}` },
            h('div', { className: 'cdh-rows' },
              h(Row, { label: 'answerer', state: approvals.armed ? 'ok' : 'disabled' }, approvals.answerer),
              h(Row, { label: t('pending') }, String(approvals.pending)),
              h(Row, { label: t('inFlight') }, String((approvals.in_flight ?? []).length))))
          : null,

        h(Card, { title: t('control'), hint: control.degraded_note ?? null },
          h('div', { className: 'cdh-rows' },
            h(Row, { label: 'available', state: control.available ? 'ok' : 'disabled' }, String(control.available)),
            h(Row, { label: t('discovery') }, String(control.discovery ?? t('unknown'))))),

        h(Card, { title: t('actions') },
          h('div', { className: 'cdh-actions cdh-actionsPad' },
            h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void exportDiagnostics() }, t('actionExport')),
            h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('plugin.prepare_reload') }, t('actionReloadCheck'))),
          h('div', { className: 'cdh-note' },
            `${t('capabilities')}: ${(status.capabilities ?? []).join(' · ') || '—'}`))));
    }

    function PanelIcon() {
      return h('svg', {
        viewBox: '0 0 24 24', width: 20, height: 20, 'aria-hidden': true, style: { display: 'block' },
        fill: 'none', stroke: 'currentColor', strokeWidth: 1.4, strokeLinecap: 'round', strokeLinejoin: 'round',
      },
      h('circle', { cx: 12, cy: 12, r: 3.2 }),
      h('path', { d: 'M12 3.2v3.1M12 17.7v3.1M3.2 12h3.1M17.7 12h3.1' }),
      h('path', { d: 'M5.8 5.8l2.2 2.2M16 16l2.2 2.2M18.2 5.8L16 8M8 16l-2.2 2.2' }));
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        // Bundle client halves get the full Client context (the same shape the
        // shipped management pages use): `ctx.effect` owns every resource and
        // the loader ignores `apply`'s return value.
        ctx.effect(() => injectStyles(), `${NS}: stylesheet`);
        ctx.effect(() => ctx.locale.register(NS, { en, zh }), `${NS}: dictionaries`);
        checkDictionaryParity();
        const t = makeTranslate(ctx);
        ctx.slots.inject('main', () => ctx.slots.register({
          name: 'main', key: PANEL_ID, locale: NS,
        }, () => h(Panel, { t })));
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist', id: PANEL_ID, order: PANEL_ORDER,
          label: () => t('nav'), locale: NS,
        }, PanelIcon));
      },
    };

    /**
     * Dictionary completeness guard. en and zh must cover the same key set; a
     * one-sided key renders as a fallback in the other language, and this makes
     * the gap visible in the console while the UI still works.
     */
    function checkDictionaryParity() {
      const zhKeys = new Set(Object.keys(zh));
      const enKeys = new Set(Object.keys(en));
      const missingInEn = [...zhKeys].filter(key => !enKeys.has(key));
      const missingInZh = [...enKeys].filter(key => !zhKeys.has(key));
      if (missingInEn.length > 0 || missingInZh.length > 0) {
        console.error(`${NS}: locale dictionaries diverge`,
          { missing_in_en: missingInEn, missing_in_zh: missingInZh });
      }
    }

    /**
     * The translate contract: `bind(NS)` returns a FUNCTION, and a lookup can
     * miss when the active locale id has no registered dictionary. This wrapper
     * guarantees a string for every known key — falling back to the bundled
     * dictionaries and, for an unknown key, naming it in the console instead of
     * rendering the literal text "undefined" in the UI.
     */
    function makeTranslate(ctx) {
      const bound = typeof ctx?.locale?.bind === 'function' ? ctx.locale.bind(NS) : null;
      return key => {
        if (typeof key !== 'string') return String(key);
        const value = bound ? bound(key) : undefined;
        if (typeof value === 'string' && value.length > 0) return value;
        const fallback = zh[key] ?? en[key];
        if (fallback === undefined) {
          console.error(`${NS}: unknown locale key "${key}"`);
          return key;
        }
        return fallback;
      };
    }

    /**
     * Insert this package's stylesheet. Idempotent per document: a reload of the
     * Client run must not stack duplicate `<style>` tags, and the returned
     * disposer removes exactly the tag this run inserted.
     */
    function injectStyles() {
      const selector = `style[data-plugin="${NS}"]`;
      document.querySelector(selector)?.remove();
      const tag = document.createElement('style');
      tag.dataset.plugin = NS;
      tag.dataset.pluginCss = 'panel';
      tag.textContent = CSS;
      document.head.appendChild(tag);
      return () => {
        document.querySelector(`${selector}[data-plugin-css="panel"]`)?.remove();
      };
    }
  },
});
