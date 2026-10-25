// Web management panel for conductor-dsh.
//
// Plain browser JavaScript: React comes from the module table, so there is no
// duplicate React and no build step. The panel is one sidebar page that reads
// the layered status and runs the same operations the agent tool and
// `/conductor` run; the Host half answers over the authenticated `/api` route.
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
      intro: '查看分层健康，管理模型目录与 DSH 内 Conductor MCP 连接',
      refresh: '刷新',
      loading: '正在读取…',
      retry: '重试',
      failed: '无法读取桥接状态。',
      layers: '分层健康（各项独立，不合并为单一“正常”）',
      projects: '项目绑定',
      catalog: '模型目录',
      mcp: 'MCP 连接',
      approvals: '原生审批',
      control: '控制面',
      actions: '管理操作',
      actionCatalog: '刷新目录',
      actionEnsure: '挂载连接',
      actionRefreshTools: '刷新工具目录',
      actionReconnect: '重连',
      actionStop: '停止',
      actionExport: '导出诊断',
      actionReloadCheck: '排空检查',
      noProjects: '还没有绑定已初始化的 Conductor 项目（缺少 .conductor/config.toml）。',
      noConnections: '尚未挂载 DSH 内的 Conductor MCP 连接。',
      externalHosts: '外部宿主（仅报告，不管理其进程）',
      operationDone: '操作完成：{summary}',
      operationFailed: '操作失败：{summary}',
      exportDone: '诊断已导出：{path}',
      notConfigured: 'mcp.enabled=false：本安装只作执行器，不挂载主控 MCP。',
      stale: '已过期',
      fresh: '新鲜',
      unknown: '未知',
      readOnly: '只读',
    };
    const en = {
      nav: 'Conductor',
      title: 'Conductor bridge',
      intro: 'Layered health, the model directory, and the DSH-owned Conductor MCP connection',
      refresh: 'Refresh',
      loading: 'Loading…',
      retry: 'Retry',
      failed: 'The bridge status could not be read.',
      layers: 'Layered health (each line is independent — no single green light)',
      projects: 'Project bindings',
      catalog: 'Model directory',
      mcp: 'MCP connections',
      approvals: 'Native approvals',
      control: 'Control plane',
      actions: 'Management',
      actionCatalog: 'Refresh catalog',
      actionEnsure: 'Mount connection',
      actionRefreshTools: 'Refresh tool directory',
      actionReconnect: 'Reconnect',
      actionStop: 'Stop',
      actionExport: 'Export diagnostics',
      actionReloadCheck: 'Drain check',
      noProjects: 'No initialized Conductor project is bound (no .conductor/config.toml).',
      noConnections: 'No DSH-owned Conductor MCP connection is mounted.',
      externalHosts: 'External hosts (reported only; their processes are not managed)',
      operationDone: 'Done: {summary}',
      operationFailed: 'Failed: {summary}',
      exportDone: 'Diagnostics exported: {path}',
      notConfigured: 'mcp.enabled=false: this installation is an executor only and mounts no controller MCP.',
      stale: 'stale',
      fresh: 'fresh',
      unknown: 'unknown',
      readOnly: 'read-only',
    };

    const CSS = `
.cdh-page { display:flex; flex-direction:column; gap:20px; box-sizing:border-box; height:100%;
  overflow:auto; padding:0 clamp(24px,4vw,48px) 48px; color:var(--dsw-alias-label-primary); }
.cdh-page > * { width:100%; max-width:960px; margin:0 auto; }
.cdh-head { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; padding-top:28px; }
.cdh-title { margin:0; font-size:20px; font-weight:500; line-height:28px; }
.cdh-intro { margin:4px 0 0; font-size:13px; line-height:20px; color:var(--dsw-alias-label-secondary); }
.cdh-card { border:0.5px solid var(--dsw-alias-separator); border-radius:var(--dsw-radius-md);
  background:var(--dsw-alias-bg-elevated); padding:16px; display:flex; flex-direction:column; gap:10px; }
.cdh-cardTitle { font-size:13px; font-weight:500; color:var(--dsw-alias-label-secondary); }
.cdh-row { display:flex; align-items:baseline; gap:8px; font-size:13px; line-height:20px; flex-wrap:wrap; }
.cdh-key { min-width:132px; color:var(--dsw-alias-label-caption); }
.cdh-value { color:var(--dsw-alias-label-primary); word-break:break-word; }
.cdh-state { font-variant-numeric:tabular-nums; }
.cdh-ok { color:var(--dsw-alias-label-primary); }
.cdh-warn { color:var(--dsw-alias-label-secondary); }
.cdh-bad { color:var(--dsw-alias-label-caption); text-decoration:underline dotted; }
.cdh-error { color:var(--dsw-alias-label-caption); font-size:13px; }
.cdh-actions { display:flex; flex-wrap:wrap; gap:8px; }
.cdh-button { height:32px; padding:0 12px; border-radius:var(--dsw-radius-md); font-size:13px;
  border:0.5px solid var(--dsw-alias-separator); background:var(--dsw-alias-bg-elevated);
  color:var(--dsw-alias-label-primary); cursor:pointer; }
.cdh-button:disabled { opacity:0.5; cursor:default; }
.cdh-note { font-size:12px; line-height:18px; color:var(--dsw-alias-label-caption); }
`;

    function useStatus() {
      const [state, setState] = React.useState({ loading: true, error: null, value: null });
      const load = React.useCallback(async () => {
        setState(previous => ({ ...previous, loading: true, error: null }));
        try {
          const response = await fetch(new URL(API_ROUTE, document.baseURI).href, {
            method: 'POST',
            headers: { 'content-type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({ method: 'status', params: {} }),
          });
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          const body = await response.json();
          if (!body || body.ok !== true) throw new Error(body?.error?.message ?? 'status failed');
          setState({ loading: false, error: null, value: body.value });
        } catch (error) {
          setState({ loading: false, error: error instanceof Error ? error.message : String(error), value: null });
        }
      }, []);
      React.useEffect(() => { void load(); }, [load]);
      return { ...state, reload: load };
    }

    const classFor = state => (state === 'ok' ? 'cdh-ok' : state === 'degraded' || state === 'unknown' ? 'cdh-warn' : 'cdh-bad');

    function Section({ title, children }) {
      return h('section', { className: 'cdh-card' },
        h('div', { className: 'cdh-cardTitle' }, title), children);
    }

    function Row({ label, value, state }) {
      return h('div', { className: 'cdh-row' },
        h('span', { className: 'cdh-key' }, label),
        h('span', { className: `cdh-value cdh-state ${state ? classFor(state) : ''}` }, value));
    }

    function Panel({ t }) {
      const { loading, error, value, reload } = useStatus();
      const [busy, setBusy] = React.useState(null);
      const [notice, setNotice] = React.useState(null);

      const operate = async (type, parameters = {}) => {
        setBusy(type);
        setNotice(null);
        try {
          const response = await fetch(new URL(API_ROUTE, document.baseURI).href, {
            method: 'POST',
            headers: { 'content-type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({ method: 'operate', params: {
              request_id: `panel-${type}-${Date.now()}`, type, parameters,
            } }),
          });
          const body = await response.json();
          if (!body?.ok) throw new Error(body?.error?.message ?? 'operation failed');
          const value = body.value;
          setNotice({ ok: value.status === 'succeeded', text: `${value.type}: ${value.status}`
            + (value.error ? ` — ${value.error.code}` : '') });
          await reload();
        } catch (operationError) {
          setNotice({ ok: false, text: operationError instanceof Error ? operationError.message : String(operationError) });
        } finally { setBusy(null); }
      };

      const exportDiagnostics = async () => {
        setBusy('export');
        try {
          const response = await fetch(new URL(API_ROUTE, document.baseURI).href, {
            method: 'POST', headers: { 'content-type': 'application/json' }, credentials: 'include',
            body: JSON.stringify({ method: 'diagnostics', params: { action: 'export' } }),
          });
          const body = await response.json();
          if (!body?.ok) throw new Error(body?.error?.message ?? 'export failed');
          setNotice({ ok: true, text: t.exportDone.replace('{path}', body.value.path) });
        } catch (exportError) {
          setNotice({ ok: false, text: exportError instanceof Error ? exportError.message : String(exportError) });
        } finally { setBusy(null); }
      };

      if (loading && !value) return h('div', { className: 'cdh-page' }, h('p', { className: 'cdh-intro' }, t.loading));
      if (error) {
        return h('div', { className: 'cdh-page' },
          h('div', { className: 'cdh-card' },
            h('div', { className: 'cdh-cardTitle' }, t.title),
            h('div', { className: 'cdh-error' }, `${t.failed} ${error}`),
            h('div', { className: 'cdh-actions' }, h('button', { className: 'cdh-button', onClick: reload }, t.retry))));
      }

      const identity = value.identity ?? {};
      const layers = value.health?.layers ?? {};
      const catalog = value.catalog ?? {};
      const mcp = value.mcp ?? {};
      const connections = mcp.connections ?? [];
      const projects = value.projects ?? [];
      const approvals = value.approvals;

      return h('div', { className: 'cdh-page' },
        h('header', { className: 'cdh-head' },
          h('div', null,
            h('h1', { className: 'cdh-title' }, t.title),
            h('p', { className: 'cdh-intro' }, t.intro)),
          h('div', { className: 'cdh-actions' },
            h('button', { className: 'cdh-button', onClick: reload, disabled: loading === true }, t.refresh))),

        h(Section, { title: t.layers },
          Object.entries(layers).map(([group, layer]) =>
            h(Row, { key: group, label: group, state: layer.state,
              value: layer.state + (layer.detail ? ` · ${JSON.stringify(layer.detail)}` : '') })),
          h('div', { className: 'cdh-note' },
            `rollup=${value.health?.rollup ?? 'unknown'} (a roll-up, not a fact) · mode=${value.mode} · config=${value.config_origin}`)),

        h(Section, { title: t.projects },
          projects.length === 0
            ? h('div', { className: 'cdh-note' }, t.noProjects)
            : projects.map(project => h('div', { key: project.project_path, className: 'cdh-row' },
              h('span', { className: 'cdh-key' }, project.project_path),
              h('span', { className: 'cdh-value' },
                `${project.role}${project.conflict ? ` · ${project.conflict}` : ''}`)))),

        h(Section, { title: t.catalog },
          h(Row, { label: 'revision', value: String(catalog.catalog_revision ?? 'null') }),
          h(Row, { label: 'freshness', state: catalog.stale ? 'degraded' : 'ok',
            value: `${catalog.stale ? t.stale : t.fresh} · complete=${String(catalog.complete)}` }),
          h(Row, { label: 'providers', value: String((catalog.providers ?? []).length) }),
          h('div', { className: 'cdh-actions' },
            h('button', { className: 'cdh-button', disabled: busy !== null,
              onClick: () => void operate('catalog.refresh', { allow_provider_network: false }) }, t.actionCatalog))),

        h(Section, { title: t.mcp },
          h(Row, { label: 'enabled', value: String(mcp.enabled ?? false) }),
          h(Row, { label: 'server', value: String(mcp.server_name ?? 'conductor') }),
          connections.length === 0
            ? h('div', { className: 'cdh-note' }, mcp.enabled ? t.noConnections : t.notConfigured)
            : connections.map(connection => h('div', { key: connection.connection_key },
              h(Row, { label: connection.connection_key, state: connection.state === 'ready' ? 'ok' : 'degraded',
                value: `${connection.state} · tools=${String(connection.tool_count)} · discovery=${String(connection.discovery_completed)}` }),
              h(Row, { label: 'tools_revision', value: String(connection.tools_revision ?? 'null') }),
              h(Row, { label: 'negotiated_protocol', value: String(connection.negotiated_protocol ?? 'not exposed by the host SDK') }))),
          h('div', { className: 'cdh-actions' },
            h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('mcp.ensure') }, t.actionEnsure),
            h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('mcp.refresh_tools') }, t.actionRefreshTools),
            h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('mcp.reconnect') }, t.actionReconnect),
            h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('mcp.stop') }, t.actionStop)),
          (mcp.external_hosts ?? []).length > 0
            ? h('div', null,
              h('div', { className: 'cdh-cardTitle' }, t.externalHosts),
              mcp.external_hosts.map(host => h(Row, { key: host.host, label: host.host, state: 'degraded',
                value: `${host.state} · ${host.management}` })))
            : null),

        approvals
          ? h(Section, { title: t.approvals },
            h(Row, { label: 'mode', value: String(approvals.mode) }),
            h(Row, { label: 'answerer', value: String(approvals.answerer) }),
            h(Row, { label: 'pending', value: String(approvals.pending) }))
          : null,

        h(Section, { title: t.control },
          h(Row, { label: 'available', state: value.control_plane?.available ? 'ok' : 'degraded',
            value: String(value.control_plane?.available ?? false) }),
          h(Row, { label: 'discovery', value: String(value.control_plane?.discovery ?? 'unknown') }),
          value.control_plane?.degraded_note
            ? h('div', { className: 'cdh-note' }, value.control_plane.degraded_note)
            : null),

        h(Section, { title: t.actions },
          h('div', { className: 'cdh-actions' },
            h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void exportDiagnostics() }, t.actionExport),
            h('button', { className: 'cdh-button', disabled: busy !== null, onClick: () => void operate('plugin.prepare_reload') }, t.actionReloadCheck)),
          notice ? h('div', { className: notice.ok ? 'cdh-note' : 'cdh-error' }, notice.text) : null,
          h('div', { className: 'cdh-note' },
            `${identity.plugin_package_version ?? '?'} · revision ${String(identity.plugin_loaded_revision ?? '').slice(0, 12)} · profile ${identity.profile_id ?? '?'}`)));
    }

    function PanelIcon() {
      return h('svg', { viewBox: '0 0 24 24', width: 20, height: 20, 'aria-hidden': true,
        style: { display: 'block' }, fill: 'none', stroke: 'currentColor', strokeWidth: 1.4,
        strokeLinecap: 'round', strokeLinejoin: 'round' },
        h('circle', { cx: 12, cy: 12, r: 3.2 }),
        h('path', { d: 'M12 3.2v3.1M12 17.7v3.1M3.2 12h3.1M17.7 12h3.1' }),
        h('path', { d: 'M5.8 5.8l2.2 2.2M16 16l2.2 2.2M18.2 5.8L16 8M8 16l-2.2 2.2' }));
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.locale.register(NS, { en, zh });
        const t = ctx.locale.bind(NS);
        const offStyles = ctx.effect(() => {
          const tag = document.createElement('style');
          tag.dataset.plugin = NS;
          tag.textContent = CSS;
          document.head.appendChild(tag);
          return () => tag.remove();
        }, `${NS}: stylesheet`);
        ctx.slots.inject('main', () => ctx.slots.register({
          name: 'main', key: PANEL_ID, locale: NS,
        }, () => h(Panel, { t })));
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist', id: PANEL_ID, order: PANEL_ORDER,
          label: () => t('nav'), locale: NS,
        }, PanelIcon));
        return () => { try { offStyles(); } catch {} };
      },
    };
  },
});
