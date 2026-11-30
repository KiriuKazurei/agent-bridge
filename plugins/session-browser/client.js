// Web half of session-browser: the left-sidebar entry, the session browser
// panel, and the bridge surface (bind a session, dispatch a task, follow the
// attempts).
//
// Plain browser JavaScript — React comes from the module table, so there is no
// duplicate React and no build step. Contracts this file must not drift from:
//   - `ctx.locale.bind(NS)` returns a translate FUNCTION: every string is
//     `t('key')` or `t('key', { n })`, never `t.key` (a function's missing
//     property renders as the literal text "undefined").
//   - Theme tokens are the ones `Theme.listTokens` reports; they appear in
//     exactly ONE place — the alias block on `.sb-root` — each with a literal
//     fallback, so a renamed token degrades the palette instead of voiding a
//     whole declaration.
//   - The Host half is reached over the panel route on the shared, session-
//     authenticated `/api` channel (`credentials: 'include'`), never by
//     requiring a Harness package.
//
// Data comes from three places, each authoritative for its own fact:
//   - `ctx.workspaces.list` — grouped workspace views plus the archive/pin sets;
//   - `ctx.sessions.list` — the flat session rows (title, running, updatedAt…);
//   - the panel route — the binding, the attempts, and the actions.
window.__ModuleLoader__.load({
  id: '@local/dsh-session-browser',
  factory(require) {
    const React = require('react');
    const h = React.createElement;
    const NS = 'session-browser';
    const PANEL_ID = 'session-browser';
    const PANEL_ORDER = 50;
    const PANEL_ROUTE = '/api/session-browser-panel';
    const POLL_MS = 3000;

    const zh = {
      nav: '会话',
      title: '会话浏览器',
      intro: '按工作区分组展示全部会话；点击任意会话即可选中。',
      loading: '正在读取会话…',
      failed: '无法读取会话列表：',
      filterPlaceholder: '筛选标题 / ID / 路径…',
      summary: '共 {n} 个会话 · {m} 个工作区',
      filtered: '筛选命中 {n} 个会话',
      noWorkspaces: '还没有注册任何工作区。',
      unknownWorkspace: '未关联工作区',
      noSessionsInWorkspace: '该工作区下暂无会话。',
      noMatches: '没有匹配的会话。',
      sessionCount: '{n} 个会话',
      selectedTitle: '选中会话',
      noneSelected: '尚未选中会话。点击上方列表中的任意会话。',
      open: '打开会话',
      openArchivedBlocked: '已归档的会话无法直接打开，请先取消归档。',
      openDone: '已打开会话 {id}',
      openFailed: '打开会话失败：',
      copyId: '复制 ID',
      copied: '已复制',
      fieldTitle: '标题',
      fieldId: 'ID',
      fieldWorkspace: '工作区',
      fieldCwd: '目录',
      fieldStatus: '状态',
      fieldUpdated: '更新时间',
      fieldSource: '来源',
      fieldParent: '父会话',
      fieldRole: '角色',
      roleController: '主控',
      roleExecutionParent: '执行父会话',
      roleExecutionChild: '执行子会话',
      roleOther: '其他',
      statusRunning: '运行中',
      statusIdle: '空闲',
      stateWorking: '执行中',
      stateAwaitingApproval: '等待审批',
      stateClosed: '已关闭',
      badgeArchived: '已归档',
      badgePinned: '已固定',
      badgeBlank: '空会话',
      badgeBound: '桥接中',
      empty: '—',
      justNow: '刚刚',
      minutesAgo: '{n} 分钟前',
      hoursAgo: '{n} 小时前',
      daysAgo: '{n} 天前',
      unknownTime: '时间未知',
      storesUnavailable: '会话数据源暂不可用（工作区或会话存储未就绪）。',
      bridge: '桥接',
      bridgeTitle: '桥接会话',
      bind: '设为桥接会话',
      unbind: '解除桥接',
      boundNone: '尚未绑定桥接会话。选中上方会话后点「设为桥接会话」。',
      boundAt: '绑定于',
      boundRecovered: '重启后恢复',
      boundRole: '角色',
      bindDone: '已绑定桥接会话 {id}',
      unbindDone: '已解除桥接会话',
      bindFailed: '桥接操作失败：',
      dispatch: '派发',
      dispatchTitle: '派发任务到桥接会话',
      dispatchHint: '任务内容将作为一条用户消息进入桥接会话；路由与 attempt 由本机 Conductor 决定后调用。',
      attemptId: '尝试 ID',
      attemptIdPlaceholder: '例如 task-a-a1',
      prompt: '任务内容',
      promptPlaceholder: '输入要派发到桥接会话的任务内容…',
      mode: '投递方式',
      modeQueue: '排队（当前回合后执行）',
      modeSteer: '插入（打断当前回合）',
      dispatchAction: '派发任务',
      dispatching: '派发中…',
      dispatchDone: '已派发尝试 {id}',
      dispatchFailed: '派发失败：',
      attempts: '尝试',
      attemptsCount: '{n} 个尝试',
      attemptsEmpty: '还没有派发记录。',
      cancel: '取消',
      cancelRequested: '已请求取消',
      statusWorking: '执行中',
      statusCancelling: '取消中',
      statusCompleted: '已完成',
      statusFailed: '失败',
      statusCancelled: '已取消',
      statusUnknown: '未知',
      drained: '已排空',
      notDrained: '未确认排空',
      requestedRoute: '请求路由',
      effectiveRoute: '实际路由',
      routeUnset: '未指定',
      recovered: '重启恢复',
      unavailable: '桥接功能不可用（Host 半边未就绪或共享 /api 通道缺失）。',
      refresh: '刷新',
    };
    const en = {
      nav: 'Sessions',
      title: 'Session browser',
      intro: 'Every session grouped by workspace; click a session to select it.',
      loading: 'Loading sessions…',
      failed: 'The session list could not be read: ',
      filterPlaceholder: 'Filter title / id / path…',
      summary: '{n} sessions · {m} workspaces',
      filtered: '{n} sessions match the filter',
      noWorkspaces: 'No workspace is registered yet.',
      unknownWorkspace: 'No workspace',
      noSessionsInWorkspace: 'No sessions in this workspace.',
      noMatches: 'No session matches the filter.',
      sessionCount: '{n} sessions',
      selectedTitle: 'Selected session',
      noneSelected: 'Nothing selected yet. Click any session in the list above.',
      open: 'Open session',
      openArchivedBlocked: 'An archived session cannot be opened; unarchive it first.',
      openDone: 'Opened session {id}',
      openFailed: 'Could not open the session: ',
      copyId: 'Copy ID',
      copied: 'Copied',
      fieldTitle: 'Title',
      fieldId: 'ID',
      fieldWorkspace: 'Workspace',
      fieldCwd: 'Directory',
      fieldStatus: 'Status',
      fieldUpdated: 'Updated',
      fieldSource: 'Source',
      fieldParent: 'Parent session',
      fieldRole: 'Role',
      roleController: 'controller',
      roleExecutionParent: 'execution parent',
      roleExecutionChild: 'execution child',
      roleOther: 'other',
      statusRunning: 'running',
      statusIdle: 'idle',
      stateWorking: 'working',
      stateAwaitingApproval: 'awaiting approval',
      stateClosed: 'closed',
      badgeArchived: 'archived',
      badgePinned: 'pinned',
      badgeBlank: 'blank',
      badgeBound: 'bridged',
      empty: '—',
      justNow: 'just now',
      minutesAgo: '{n} min ago',
      hoursAgo: '{n} h ago',
      daysAgo: '{n} d ago',
      unknownTime: 'unknown time',
      storesUnavailable: 'The session data sources are not ready (workspace or session stores unavailable).',
      bridge: 'Bridge',
      bridgeTitle: 'Bridge session',
      bind: 'Bind as bridge session',
      unbind: 'Unbind',
      boundNone: 'No bridge session is bound. Select a session above, then choose “Bind as bridge session”.',
      boundAt: 'Bound at',
      boundRecovered: 'recovered after restart',
      boundRole: 'Role',
      bindDone: 'Bound bridge session {id}',
      unbindDone: 'Bridge session unbound',
      bindFailed: 'The bridge action failed: ',
      dispatch: 'Dispatch',
      dispatchTitle: 'Dispatch a task to the bridge session',
      dispatchHint: 'The task text is admitted as one user message in the bridge session; the route and the attempt are decided by the local Conductor before it calls in.',
      attemptId: 'Attempt ID',
      attemptIdPlaceholder: 'e.g. task-a-a1',
      prompt: 'Task',
      promptPlaceholder: 'Enter the task to dispatch to the bridge session…',
      mode: 'Delivery',
      modeQueue: 'queue (after the current turn)',
      modeSteer: 'steer (interrupt the current turn)',
      dispatchAction: 'Dispatch task',
      dispatching: 'Dispatching…',
      dispatchDone: 'Dispatched attempt {id}',
      dispatchFailed: 'The dispatch failed: ',
      attempts: 'Attempts',
      attemptsCount: '{n} attempts',
      attemptsEmpty: 'No dispatches yet.',
      cancel: 'Cancel',
      cancelRequested: 'cancellation requested',
      statusWorking: 'working',
      statusCancelling: 'cancelling',
      statusCompleted: 'completed',
      statusFailed: 'failed',
      statusCancelled: 'cancelled',
      statusUnknown: 'unknown',
      drained: 'drained',
      notDrained: 'not drained',
      requestedRoute: 'requested route',
      effectiveRoute: 'effective route',
      routeUnset: 'not set',
      recovered: 'recovered',
      unavailable: 'The bridge surface is unavailable (the Host half is not ready or the shared /api channel is missing).',
      refresh: 'Refresh',
    };

    const CSS = `
.sb-root {
  --sb-border: var(--dsw-alias-border-l1, rgba(128, 128, 128, 0.35));
  --sb-border-strong: var(--dsw-alias-border-l2, rgba(128, 128, 128, 0.55));
  --sb-surface: var(--dsw-alias-bg-layer-1, rgba(128, 128, 128, 0.06));
  --sb-surface-2: var(--dsw-alias-bg-layer-2, rgba(128, 128, 128, 0.045));
  --sb-text: var(--dsw-alias-label-primary, currentColor);
  --sb-text-dim: var(--dsw-alias-label-secondary, color-mix(in srgb, currentColor 62%, transparent));
  --sb-brand: var(--dsw-alias-brand-primary, currentColor);
  --sb-ok: var(--dsw-alias-state-success-primary, #4ade80);
  --sb-warn: var(--dsw-alias-state-warn-primary, #fbbf24);
  --sb-bad: var(--dsw-alias-state-error-primary, #f87171);
  --sb-idle: var(--dsw-alias-state-idle-primary, rgba(128, 128, 128, 0.85));
  box-sizing: border-box; height: 100%; overflow: auto; padding: 0 24px 56px;
  color: var(--sb-text);
}
.sb-col { width: 100%; max-width: 1080px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }
.sb-head { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between;
  gap: 16px; padding-top: 30px; }
.sb-title { margin: 0; font-size: 20px; font-weight: 600; line-height: 28px; }
.sb-sub { margin: 4px 0 0; font-size: 13px; line-height: 20px; color: var(--sb-text-dim); }
.sb-meta { margin: 10px 0 0; display: flex; flex-wrap: wrap; gap: 6px;
  font-size: 11px; line-height: 18px; color: var(--sb-text-dim); }
.sb-chip { padding: 1px 8px; border-radius: 999px; border: 1px solid var(--sb-border); }
.sb-mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-variant-numeric: tabular-nums; }
.sb-filter { display: flex; }
.sb-input { flex: 1; height: 34px; padding: 0 12px; border-radius: 9px; font-size: 13px;
  border: 1px solid var(--sb-border-strong); background: transparent; color: var(--sb-text); }
.sb-input:focus-visible { outline: 2px solid var(--sb-brand); outline-offset: 1px; }
.sb-textarea { width: 100%; min-height: 88px; padding: 8px 12px; border-radius: 9px; font-size: 13px;
  line-height: 20px; border: 1px solid var(--sb-border-strong); background: transparent;
  color: var(--sb-text); resize: vertical; box-sizing: border-box; font-family: inherit; }
.sb-textarea:focus-visible { outline: 2px solid var(--sb-brand); outline-offset: 1px; }
.sb-select { height: 30px; padding: 0 8px; border-radius: 8px; font-size: 12px;
  border: 1px solid var(--sb-border-strong); background: transparent; color: var(--sb-text); }
.sb-body { display: grid; grid-template-columns: minmax(0, 1fr) 320px; gap: 16px; align-items: start; }
@media (max-width: 900px) { .sb-body { grid-template-columns: minmax(0, 1fr); } }
.sb-groups { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.sb-card { background: var(--sb-surface); border: 1px solid var(--sb-border);
  border-radius: 12px; overflow: hidden; }
.sb-groupHead { display: flex; align-items: center; gap: 10px; width: 100%; padding: 11px 16px;
  border: 0; background: transparent; cursor: pointer; text-align: left; color: inherit; font: inherit; }
.sb-groupHead:hover { background: color-mix(in srgb, currentColor 4%, transparent); }
.sb-groupIcon { flex: none; color: var(--sb-text-dim); display: inline-flex; }
.sb-groupName { font-size: 13px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sb-groupPath { font-size: 11px; color: var(--sb-text-dim); overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; flex: 1; min-width: 0; }
.sb-groupCount { font-size: 11px; color: var(--sb-text-dim); white-space: nowrap; }
.sb-caret { font-size: 10px; color: var(--sb-text-dim); width: 12px; text-align: center; }
.sb-rows { display: flex; flex-direction: column; }
.sb-row { display: flex; align-items: center; gap: 10px; width: 100%; padding: 8px 16px;
  border: 0; border-top: 1px solid color-mix(in srgb, var(--sb-border) 60%, transparent);
  background: transparent; cursor: pointer; text-align: left; color: inherit; font: inherit; }
.sb-row:hover { background: color-mix(in srgb, currentColor 4%, transparent); }
.sb-row[aria-pressed='true'] { background: color-mix(in srgb, var(--sb-brand) 12%, transparent); }
.sb-row:focus-visible { outline: 2px solid var(--sb-brand); outline-offset: -2px; }
.sb-dot { flex: none; width: 7px; height: 7px; border-radius: 50%; background: var(--sb-idle); }
.sb-dot[data-running='true'] { background: var(--sb-ok); }
.sb-dot[data-awaiting='true'] { background: var(--sb-warn); }
.sb-rowMain { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.sb-rowTitle { font-size: 13px; line-height: 18px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sb-rowId { font-size: 11px; line-height: 16px; color: var(--sb-text-dim); overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
.sb-rowTime { font-size: 11px; line-height: 16px; color: var(--sb-text-dim); white-space: nowrap; }
.sb-badges { display: inline-flex; flex-wrap: wrap; gap: 4px; }
.sb-badge { padding: 0 7px; border-radius: 999px; font-size: 10px; line-height: 16px;
  border: 1px solid var(--sb-border); color: var(--sb-text-dim); white-space: nowrap; }
.sb-badge[data-kind='pinned'] { color: var(--sb-warn); border-color: color-mix(in srgb, var(--sb-warn) 45%, transparent); }
.sb-badge[data-kind='bound'] { color: var(--sb-brand); border-color: color-mix(in srgb, var(--sb-brand) 45%, transparent); }
.sb-badge[data-kind='archived'] { color: var(--sb-idle); }
.sb-badge[data-kind='blank'] { color: var(--sb-text-dim); }
.sb-empty { padding: 12px 16px; font-size: 12px; line-height: 18px; color: var(--sb-text-dim); }
.sb-detail { position: sticky; top: 16px; background: var(--sb-surface);
  border: 1px solid var(--sb-border); border-radius: 12px; overflow: hidden; }
.sb-detailHead { display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 12px 16px; border-bottom: 1px solid var(--sb-border); }
.sb-detailTitle { font-size: 13px; font-weight: 600; }
.sb-detailBody { padding: 12px 16px; display: flex; flex-direction: column; gap: 10px; }
.sb-field { display: grid; grid-template-columns: 84px minmax(0, 1fr); gap: 10px; align-items: baseline;
  font-size: 12px; line-height: 18px; }
.sb-fieldLabel { color: var(--sb-text-dim); }
.sb-fieldValue { overflow-wrap: anywhere; }
.sb-idRow { display: flex; align-items: center; gap: 8px; }
.sb-idText { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.sb-button { height: 30px; padding: 0 12px; border-radius: 8px; font-size: 13px; line-height: 1;
  border: 1px solid var(--sb-border-strong); background: transparent; cursor: pointer; color: var(--sb-text); }
.sb-button:hover:not(:disabled) { background: color-mix(in srgb, currentColor 7%, transparent); }
.sb-button:disabled { opacity: 0.45; cursor: default; }
.sb-primary { background: var(--sb-brand); border-color: transparent;
  color: var(--dsw-alias-bg-base, #fff); }
.sb-small { height: 24px; padding: 0 8px; font-size: 11px; }
.sb-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.sb-notice { padding: 8px 12px; border-radius: 8px; font-size: 12px; line-height: 18px; }
.sb-notice[data-ok='true'] { color: var(--sb-ok);
  background: color-mix(in srgb, var(--sb-ok) 10%, transparent); }
.sb-notice[data-ok='false'] { color: var(--sb-bad);
  background: color-mix(in srgb, var(--sb-bad) 10%, transparent); }
.sb-note { font-size: 11px; line-height: 16px; color: var(--sb-text-dim); margin: 0; }
.sb-banner { padding: 12px 16px; border-radius: 12px; font-size: 13px; line-height: 20px;
  border: 1px solid var(--sb-border); background: var(--sb-surface); color: var(--sb-text-dim); }
.sb-banner[data-kind='error'] { color: var(--sb-bad); }
.sb-attempts { display: flex; flex-direction: column; }
.sb-attempt { display: flex; align-items: center; gap: 10px; padding: 9px 16px; flex-wrap: wrap;
  border-top: 1px solid color-mix(in srgb, var(--sb-border) 60%, transparent); }
.sb-attempt:first-child { border-top: 0; }
.sb-attemptMain { flex: 1; min-width: 200px; display: flex; flex-direction: column; gap: 2px; }
.sb-attemptId { font-size: 12px; line-height: 17px; }
.sb-attemptMeta { font-size: 11px; line-height: 16px; color: var(--sb-text-dim); }
.sb-pill { display: inline-flex; align-items: center; gap: 5px; height: 20px; padding: 0 9px;
  border-radius: 999px; font-size: 11px; line-height: 1; white-space: nowrap; }
.sb-pill::before { content: ''; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.sb-pill[data-state='working'], .sb-pill[data-state='cancelling'] { color: var(--sb-warn);
  background: color-mix(in srgb, var(--sb-warn) 12%, transparent); }
.sb-pill[data-state='completed'] { color: var(--sb-ok);
  background: color-mix(in srgb, var(--sb-ok) 12%, transparent); }
.sb-pill[data-state='failed'] { color: var(--sb-bad);
  background: color-mix(in srgb, var(--sb-bad) 12%, transparent); }
.sb-pill[data-state='cancelled'] { color: var(--sb-idle);
  background: color-mix(in srgb, var(--sb-idle) 16%, transparent); }
.sb-pill[data-state='unknown'] { color: var(--sb-text-dim);
  background: color-mix(in srgb, var(--sb-text-dim) 14%, transparent); }
`;

    // ------------------------------------------------------------------ utils

    const stringOrNull = value => (typeof value === 'string' && value.length > 0 ? value : null);

    /** Relative time with the absolute stamp in the tooltip; never a guess. */
    function formatTime(t, ms) {
      if (!Number.isFinite(ms)) return t('unknownTime');
      const delta = Date.now() - ms;
      if (delta < 60_000) return t('justNow');
      if (delta < 3_600_000) return t('minutesAgo', { n: Math.floor(delta / 60_000) });
      if (delta < 86_400_000) return t('hoursAgo', { n: Math.floor(delta / 3_600_000) });
      return t('daysAgo', { n: Math.floor(delta / 86_400_000) });
    }

    const absoluteTime = ms => (Number.isFinite(ms) ? new Date(ms).toLocaleString() : '');

    const roleLabel = (t, role) => (role === 'controller' ? t('roleController')
      : role === 'execution_parent' ? t('roleExecutionParent')
        : role === 'execution_child' ? t('roleExecutionChild') : t('roleOther'));

    const statusLabel = (t, status) => (status === 'working' ? t('statusWorking')
      : status === 'cancelling' ? t('statusCancelling')
        : status === 'completed' ? t('statusCompleted')
          : status === 'failed' ? t('statusFailed')
            : status === 'cancelled' ? t('statusCancelled') : t('statusUnknown'));

    const routeLabel = (t, route) => {
      if (!route || (!route.provider && !route.model)) return t('routeUnset');
      const effort = route.reasoning_effort === undefined || route.reasoning_effort === null
        ? '' : ` · effort=${route.reasoning_effort}`;
      return `${route.provider ?? '?'}/${route.model ?? '?'}${effort}`;
    };

    // ------------------------------------------------------------- data model

    /**
     * Join the two shipped stores into grouped rows. The join is memoized on
     * the two snapshot references so React's external-store hook sees a stable
     * value between store changes.
     */
    function createModel(ctx) {
      const workspaceStore = ctx.workspaces?.list;
      const sessionStore = ctx.sessions?.list;
      const available = typeof workspaceStore?.getSnapshot === 'function'
        && typeof sessionStore?.getSnapshot === 'function';

      const rowOf = (byId, id, flags) => {
        const row = byId[id];
        return {
          id,
          title: stringOrNull(row?.displayTitle) ?? stringOrNull(row?.title),
          cwd: stringOrNull(row?.cwd),
          updatedAt: Number.isFinite(row?.updatedAt) ? row.updatedAt : null,
          running: row?.running === true,
          blank: row?.blank === true,
          origin: stringOrNull(row?.origin),
          parentId: stringOrNull(row?.parentId),
          archived: flags.archived,
          pinned: flags.pinned,
        };
      };

      const build = () => {
        const workspaceState = workspaceStore.getSnapshot() ?? {};
        const sessionState = sessionStore.getSnapshot() ?? {};
        const byId = sessionState.byId ?? {};
        const pinnedOrder = Array.isArray(workspaceState.pinnedSessionIds)
          ? workspaceState.pinnedSessionIds.map(String) : [];
        const pinnedSet = new Set(pinnedOrder);
        const archivedSet = new Set(Array.isArray(workspaceState.archivedSessionIds)
          ? workspaceState.archivedSessionIds.map(String) : []);
        const items = Array.isArray(workspaceState.items) ? workspaceState.items : [];

        const seen = new Set();
        const groups = [];
        for (const item of items) {
          const ids = Array.isArray(item?.sessionIds) ? item.sessionIds.map(String) : [];
          // Pinned sessions surface first, in pin order; the workspace's own
          // display order is preserved for everything else, archived included.
          const ordered = [
            ...pinnedOrder.filter(id => ids.includes(id)),
            ...ids.filter(id => !pinnedSet.has(id)),
          ];
          const rows = [];
          for (const id of ordered) {
            if (seen.has(id)) continue;
            seen.add(id);
            rows.push(rowOf(byId, id, { archived: archivedSet.has(id), pinned: pinnedSet.has(id) }));
          }
          groups.push({
            id: stringOrNull(item?.workspaceId) ?? stringOrNull(item?.path),
            title: stringOrNull(item?.title) ?? stringOrNull(item?.path),
            path: stringOrNull(item?.path),
            rows,
          });
        }

        // Sessions no workspace accounts for still belong in the browser.
        const allIds = Array.isArray(sessionState.ids)
          ? sessionState.ids.map(String) : Object.keys(byId);
        const ungrouped = allIds.filter(id => !seen.has(id));
        if (ungrouped.length > 0) {
          groups.push({
            id: null,
            title: null,
            path: null,
            rows: ungrouped.map(id => {
              seen.add(id);
              return rowOf(byId, id, { archived: archivedSet.has(id), pinned: pinnedSet.has(id) });
            }),
          });
        }

        const flat = new Map();
        let total = 0;
        for (const group of groups) for (const row of group.rows) { flat.set(row.id, row); total += 1; }

        // `phase` is "pending" | "ready" on both stores; `state` is the
        // workspace model's "loading" | "idle" | "error". Either naming a
        // not-yet-ready condition with no rows means "still loading".
        const readiness = `${String(workspaceState.phase ?? '')} ${String(workspaceState.state ?? '')} ${String(sessionState.phase ?? '')}`.toLowerCase();
        const error = workspaceState.error ?? sessionState.error ?? null;
        return {
          available,
          groups,
          flat,
          total,
          workspaceCount: items.length,
          readiness,
          error: error ?? null,
        };
      };

      let lastWorkspaceSnapshot;
      let lastSessionSnapshot;
      let lastValue;
      const read = () => {
        if (!available) {
          return { available: false, groups: [], flat: new Map(), total: 0, workspaceCount: 0, readiness: '', error: null };
        }
        const workspaceSnapshot = workspaceStore.getSnapshot();
        const sessionSnapshot = sessionStore.getSnapshot();
        if (workspaceSnapshot === lastWorkspaceSnapshot && sessionSnapshot === lastSessionSnapshot && lastValue) {
          return lastValue;
        }
        lastWorkspaceSnapshot = workspaceSnapshot;
        lastSessionSnapshot = sessionSnapshot;
        lastValue = build();
        return lastValue;
      };

      const subscribe = listener => {
        if (!available) return () => {};
        const unsubscribeWorkspace = typeof workspaceStore.subscribe === 'function'
          ? workspaceStore.subscribe(listener) : () => {};
        const unsubscribeSession = typeof sessionStore.subscribe === 'function'
          ? sessionStore.subscribe(listener) : () => {};
        return () => { unsubscribeWorkspace(); unsubscribeSession(); };
      };

      return { available, read, subscribe };
    }

    /** Subscribe a component to the joined model with a stable snapshot. */
    function useModel(model) {
      const subscribe = React.useCallback(listener => model.subscribe(listener), [model]);
      const getSnapshot = React.useCallback(() => model.read(), [model]);
      if (typeof React.useSyncExternalStore === 'function') {
        return React.useSyncExternalStore(subscribe, getSnapshot);
      }
      const [value, setValue] = React.useState(getSnapshot);
      React.useEffect(() => subscribe(() => setValue(getSnapshot())), [subscribe, getSnapshot]);
      return value;
    }

    // ------------------------------------------------------- Host panel route

    /** One call to the Host half over the shared, session-authenticated channel. */
    async function callHost(method, params = {}) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 30_000);
      try {
        const response = await fetch(new URL(PANEL_ROUTE, document.baseURI).href, {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          credentials: 'include',
          body: JSON.stringify({ method, params }),
          signal: controller.signal,
        });
        let body = null;
        try { body = await response.json(); } catch { body = null; }
        if (!response.ok || !body || body.ok !== true) {
          const message = body?.error?.message;
          throw new Error(typeof message === 'string' && message.length > 0
            ? message : `${method} failed with HTTP ${response.status}`);
        }
        return body.value;
      } finally {
        clearTimeout(timer);
      }
    }

    // -------------------------------------------------------------- components

    function FolderIcon() {
      return h('svg', {
        viewBox: '0 0 24 24', width: 15, height: 15, 'aria-hidden': true,
        fill: 'none', stroke: 'currentColor', strokeWidth: 1.5, strokeLinecap: 'round', strokeLinejoin: 'round',
      }, h('path', { d: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z' }));
    }

    function CopyIcon() {
      return h('svg', {
        viewBox: '0 0 24 24', width: 13, height: 13, 'aria-hidden': true,
        fill: 'none', stroke: 'currentColor', strokeWidth: 1.5, strokeLinecap: 'round', strokeLinejoin: 'round',
      }, h('rect', { x: 9, y: 9, width: 11, height: 11, rx: 2 }),
        h('path', { d: 'M5 15V5a2 2 0 0 1 2-2h8' }));
    }

    function Badge({ kind, children }) {
      return h('span', { className: 'sb-badge', 'data-kind': kind }, children);
    }

    function Pill({ state, children }) {
      return h('span', { className: 'sb-pill', 'data-state': state }, children);
    }

    function SessionRow({ row, selected, onSelect, t, bound }) {
      const title = row.title ?? row.id;
      return h('button', {
        type: 'button',
        className: 'sb-row',
        'aria-pressed': selected ? 'true' : 'false',
        onClick: () => onSelect(row.id),
      },
      h('span', {
        className: 'sb-dot',
        'data-running': String(row.running),
        'data-awaiting': String(row.awaitingApproval === true),
      }),
      h('span', { className: 'sb-rowMain' },
        h('span', { className: 'sb-rowTitle' }, title),
        h('span', { className: 'sb-rowId sb-mono' }, row.id)),
      h('span', { className: 'sb-badges' },
        bound ? h(Badge, { key: 'bd', kind: 'bound' }, t('badgeBound')) : null,
        row.pinned ? h(Badge, { key: 'p', kind: 'pinned' }, t('badgePinned')) : null,
        row.archived ? h(Badge, { key: 'a', kind: 'archived' }, t('badgeArchived')) : null,
        row.blank ? h(Badge, { key: 'b', kind: 'blank' }, t('badgeBlank')) : null),
      h('span', { className: 'sb-rowTime', title: absoluteTime(row.updatedAt) }, formatTime(t, row.updatedAt)));
    }

    function WorkspaceGroup({ group, t, selectedId, onSelect, boundId }) {
      const [open, setOpen] = React.useState(true);
      const name = group.title ?? t('unknownWorkspace');
      return h('section', { className: 'sb-card' },
        h('button', {
          type: 'button', className: 'sb-groupHead', 'aria-expanded': open ? 'true' : 'false',
          onClick: () => setOpen(current => !current),
        },
        h('span', { className: 'sb-caret' }, open ? '▾' : '▸'),
        h('span', { className: 'sb-groupIcon' }, h(FolderIcon)),
        h('span', { className: 'sb-groupName' }, name),
        group.path ? h('span', { className: 'sb-groupPath sb-mono' }, group.path) : h('span', { className: 'sb-groupPath' }),
        h('span', { className: 'sb-groupCount' }, t('sessionCount', { n: group.rows.length }))),
        open
          ? (group.rows.length === 0
            ? h('div', { className: 'sb-empty' }, t('noSessionsInWorkspace'))
            : h('div', { className: 'sb-rows' },
              group.rows.map(row => h(SessionRow, {
                key: row.id, row, t, selected: row.id === selectedId, onSelect, bound: row.id === boundId,
              }))))
          : null);
    }

    function DetailCard({ row, t, onOpen, notice, onBind, bindBusy, bound }) {
      // Hooks first, always: the card mounts with and without a selection.
      const [copied, setCopied] = React.useState(false);
      const copyTimer = React.useRef(null);
      React.useEffect(() => () => { if (copyTimer.current) clearTimeout(copyTimer.current); }, []);
      if (!row) {
        return h('aside', { className: 'sb-detail' },
          h('div', { className: 'sb-detailHead' }, h('span', { className: 'sb-detailTitle' }, t('selectedTitle'))),
          h('div', { className: 'sb-detailBody' }, h('p', { className: 'sb-note' }, t('noneSelected'))));
      }
      const copy = () => {
        const done = () => {
          setCopied(true);
          copyTimer.current = setTimeout(() => setCopied(false), 2000);
        };
        try {
          const clipboard = navigator.clipboard;
          if (clipboard?.writeText) void clipboard.writeText(row.id).then(done, () => {});
          else done();
        } catch { /* a denied clipboard permission must not break the panel */ }
      };
      return h('aside', { className: 'sb-detail' },
        h('div', { className: 'sb-detailHead' },
          h('span', { className: 'sb-detailTitle' }, t('selectedTitle')),
          h('span', { className: 'sb-badges' },
            row.running ? h(Pill, { key: 'r', state: 'working' }, t('statusRunning')) : null,
            bound ? h(Badge, { key: 'bd', kind: 'bound' }, t('badgeBound')) : null,
            row.pinned ? h(Badge, { key: 'p', kind: 'pinned' }, t('badgePinned')) : null,
            row.archived ? h(Badge, { key: 'a', kind: 'archived' }, t('badgeArchived')) : null,
            row.blank ? h(Badge, { key: 'b', kind: 'blank' }, t('badgeBlank')) : null)),
        h('div', { className: 'sb-detailBody' },
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('fieldTitle')),
            h('span', { className: 'sb-fieldValue' }, row.title ?? t('empty'))),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('fieldId')),
            h('span', { className: 'sb-fieldValue sb-idRow sb-mono' },
              h('span', { className: 'sb-idText' }, row.id),
              h('button', {
                type: 'button', className: 'sb-button sb-small', onClick: copy,
                'aria-label': t('copyId'), title: t('copyId'),
              }, copied ? t('copied') : h(CopyIcon)))),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('fieldWorkspace')),
            h('span', { className: 'sb-fieldValue' }, row.group?.title ?? t('unknownWorkspace'))),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('fieldCwd')),
            h('span', { className: 'sb-fieldValue sb-mono' }, row.cwd ?? t('empty'))),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('fieldRole')),
            h('span', { className: 'sb-fieldValue' }, roleLabel(t, row.hostRole ?? 'other'))),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('fieldStatus')),
            h('span', { className: 'sb-fieldValue' },
              row.running ? t('statusRunning')
                : (row.awaitingApproval === true ? t('stateAwaitingApproval') : t('statusIdle')))),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('fieldUpdated')),
            h('span', { className: 'sb-fieldValue', title: absoluteTime(row.updatedAt) }, formatTime(t, row.updatedAt))),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('fieldSource')),
            h('span', { className: 'sb-fieldValue' }, row.origin ?? t('empty'))),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('fieldParent')),
            h('span', { className: 'sb-fieldValue sb-mono' }, row.parentId ?? t('empty'))),
          h('div', { className: 'sb-actions' },
            h('button', {
              type: 'button', className: 'sb-button',
              disabled: row.archived === true || bindBusy === true,
              onClick: () => onBind(row.id),
              title: row.archived ? t('openArchivedBlocked') : undefined,
            }, bound ? t('badgeBound') : t('bind')),
            h('button', {
              type: 'button', className: 'sb-button sb-primary',
              disabled: row.archived === true, onClick: () => onOpen(row.id),
              title: row.archived ? t('openArchivedBlocked') : undefined,
            }, t('open'))),
          notice ? h('div', { className: 'sb-notice', 'data-ok': String(notice.ok) }, notice.text) : null));
    }

    function BridgeCard({ t, bridge, onUnbind, busy }) {
      const bound = bridge?.bound ?? null;
      return h('section', { className: 'sb-card' },
        h('div', { className: 'sb-detailHead' },
          h('span', { className: 'sb-detailTitle' }, t('bridgeTitle')),
          bound ? h(Badge, { kind: 'bound' }, t('badgeBound')) : null),
        h('div', { className: 'sb-detailBody' },
          bound === null
            ? h('p', { className: 'sb-note' }, t('boundNone'))
            : h('div', null,
              h('div', { className: 'sb-field' },
                h('span', { className: 'sb-fieldLabel' }, t('selectedTitle')),
                h('span', { className: 'sb-fieldValue' }, bound.session_id)),
              h('div', { className: 'sb-field' },
                h('span', { className: 'sb-fieldLabel' }, t('fieldCwd')),
                h('span', { className: 'sb-fieldValue sb-mono' }, bound.cwd ?? t('empty'))),
              h('div', { className: 'sb-field' },
                h('span', { className: 'sb-fieldLabel' }, t('boundRole')),
                h('span', { className: 'sb-fieldValue' }, roleLabel(t, bound.role))),
              h('div', { className: 'sb-field' },
                h('span', { className: 'sb-fieldLabel' }, t('boundAt')),
                h('span', { className: 'sb-fieldValue', title: absoluteTime((bound.selected_at ?? 0) * 1000) },
                  formatTime(t, (bound.selected_at ?? 0) * 1000)),
                bound.recovered === true ? h(Badge, { kind: 'blank' }, t('boundRecovered')) : null),
              h('div', { className: 'sb-field' },
                h('span', { className: 'sb-fieldLabel' }, t('requestedRoute')),
                h('span', { className: 'sb-fieldValue' }, routeLabel(t, bound.requested_route)))),
          h('div', { className: 'sb-actions' },
            bound === null ? null : h('button', {
              type: 'button', className: 'sb-button', disabled: busy === true, onClick: onUnbind,
            }, t('unbind')))));
    }

    function DispatchCard({ t, bound, onDispatch, busy }) {
      const [attemptId, setAttemptId] = React.useState('');
      const [prompt, setPrompt] = React.useState('');
      const [mode, setMode] = React.useState('queue');
      const canDispatch = bound !== null && attemptId.trim().length > 0 && prompt.trim().length > 0;
      return h('section', { className: 'sb-card' },
        h('div', { className: 'sb-detailHead' },
          h('span', { className: 'sb-detailTitle' }, t('dispatchTitle'))),
        h('div', { className: 'sb-detailBody' },
          h('p', { className: 'sb-note' }, t('dispatchHint')),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('attemptId')),
            h('input', {
              className: 'sb-input', type: 'text', value: attemptId,
              placeholder: t('attemptIdPlaceholder'),
              onChange: event => setAttemptId(event.target.value),
            })),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('prompt')),
            h('textarea', {
              className: 'sb-textarea', value: prompt,
              placeholder: t('promptPlaceholder'),
              onChange: event => setPrompt(event.target.value),
            })),
          h('div', { className: 'sb-field' },
            h('span', { className: 'sb-fieldLabel' }, t('mode')),
            h('span', { className: 'sb-fieldValue' },
              h('select', {
                className: 'sb-select', value: mode,
                onChange: event => setMode(event.target.value),
              },
              h('option', { value: 'queue' }, t('modeQueue')),
              h('option', { value: 'steer' }, t('modeSteer'))))),
          h('div', { className: 'sb-actions' },
            h('button', {
              type: 'button', className: 'sb-button sb-primary',
              disabled: busy === true || !canDispatch,
              onClick: () => onDispatch({ attempt_id: attemptId.trim(), prompt, mode }),
            }, busy === true ? t('dispatching') : t('dispatchAction')))));
    }

    function AttemptsCard({ t, attempts, onCancel, busy }) {
      const items = Array.isArray(attempts) ? attempts : [];
      return h('section', { className: 'sb-card' },
        h('div', { className: 'sb-detailHead' },
          h('span', { className: 'sb-detailTitle' }, t('attempts')),
          h('span', { className: 'sb-groupCount' }, t('attemptsCount', { n: items.length }))),
        items.length === 0
          ? h('div', { className: 'sb-empty' }, t('attemptsEmpty'))
          : h('div', { className: 'sb-attempts' },
            items.map(attempt => h('div', { key: attempt.attempt_id, className: 'sb-attempt' },
              h('div', { className: 'sb-attemptMain' },
                h('span', { className: 'sb-attemptId sb-mono' }, attempt.attempt_id),
                h('span', { className: 'sb-attemptMeta' },
                  `${t('fieldSession')}: ${attempt.session_id} · `
                  + `${t('fieldStatus')}: ${formatTime(t, attempt.updated_at ?? attempt.created_at ?? null)}`
                  + (attempt.drained === true ? ` · ${t('drained')}` : ` · ${t('notDrained')}`)
                  + (attempt.recovered === true ? ` · ${t('recovered')}` : '')),
                h('span', { className: 'sb-attemptMeta' },
                  `${t('requestedRoute')}: ${routeLabel(t, attempt.requested_route)}`
                  + (attempt.effective_route ? ` · ${t('effectiveRoute')}: ${routeLabel(t, attempt.effective_route)}` : '')),
                attempt.error
                  ? h('span', { className: 'sb-attemptMeta' },
                    `${attempt.error.code ?? 'error'}: ${attempt.error.message ?? ''}`)
                  : null,
                attempt.note ? h('span', { className: 'sb-attemptMeta' }, attempt.note) : null),
              h(Pill, { state: attempt.status }, statusLabel(t, attempt.status)),
              ['working', 'cancelling'].includes(attempt.status)
                ? h('button', {
                  type: 'button', className: 'sb-button sb-small',
                  disabled: busy === attempt.attempt_id,
                  onClick: () => onCancel(attempt.attempt_id),
                }, t('cancel'))
                : null))));
    }

    function Panel({ t, model, openSession }) {
      const data = useModel(model);
      const [filter, setFilter] = React.useState('');
      const [selectedId, setSelectedId] = React.useState(null);
      const [notice, setNotice] = React.useState(null);
      const [bridge, setBridge] = React.useState(null);
      const [bridgeError, setBridgeError] = React.useState(null);
      const [busy, setBusy] = React.useState(null);

      const loadBridge = React.useCallback(async () => {
        try {
          const value = await callHost('status');
          setBridge(value);
          setBridgeError(null);
        } catch (error) {
          setBridgeError(error instanceof Error ? error.message : String(error));
        }
      }, []);
      React.useEffect(() => {
        void loadBridge();
        const timer = setInterval(() => { void loadBridge(); }, POLL_MS);
        return () => clearInterval(timer);
      }, [loadBridge]);

      if (!data.available) {
        return h('div', { className: 'sb-root' }, h('div', { className: 'sb-col' },
          h('div', { className: 'sb-banner' }, t('storesUnavailable'))));
      }

      const query = filter.trim().toLowerCase();
      const matches = (row, group) => query.length === 0
        || row.id.toLowerCase().includes(query)
        || (row.title ?? '').toLowerCase().includes(query)
        || (row.cwd ?? '').toLowerCase().includes(query)
        || (group.title ?? '').toLowerCase().includes(query)
        || (group.path ?? '').toLowerCase().includes(query);

      // Each rendered group carries its own filtered rows, so the header count
      // and the list always agree with what the filter matched.
      const groups = data.groups
        .map(group => ({ group, rows: group.rows.filter(row => matches(row, group)) }))
        .filter(entry => entry.rows.length > 0 || query.length === 0)
        .map(entry => ({ ...entry.group, rows: entry.rows }));
      const shown = groups.reduce((sum, group) => sum + group.rows.length, 0);

      if (data.total === 0 && data.error) {
        return h('div', { className: 'sb-root' }, h('div', { className: 'sb-col' },
          h('div', { className: 'sb-banner', 'data-kind': 'error' },
            `${t('failed')} ${data.error.message ?? String(data.error)}`)));
      }
      if (data.total === 0 && /load|pending|init|connect|start/.test(data.readiness)) {
        return h('div', { className: 'sb-root' }, h('div', { className: 'sb-col' },
          h('div', { className: 'sb-banner' }, t('loading'))));
      }

      const bound = bridge?.bound ?? null;
      const boundId = bound?.session_id ?? null;

      // Host-side facts for the selected row: role, bindability, state. The
      // snapshot is the authority; a row it does not name stays unknown.
      const hostRow = selectedId
        ? (bridge?.sessions?.sessions ?? []).find(row => row.session_id === selectedId) ?? null
        : null;
      const selectedRow = selectedId ? data.flat.get(selectedId) ?? null : null;
      const groupOf = new Map();
      for (const group of data.groups) for (const row of group.rows) groupOf.set(row.id, group);
      const detailRow = selectedRow === null ? null : {
        ...selectedRow,
        group: groupOf.get(selectedRow.id) ?? null,
        hostRole: hostRow?.role ?? 'other',
        awaitingApproval: hostRow?.state === 'awaiting_approval',
      };

      const onSelect = id => setSelectedId(current => (current === id ? null : id));
      const onOpen = id => {
        setNotice(null);
        try {
          openSession(id);
          setNotice({ ok: true, text: t('openDone', { id }) });
        } catch (error) {
          setNotice({ ok: false, text: `${t('openFailed')} ${error?.message ?? String(error)}` });
        }
      };
      const onBind = async id => {
        setNotice(null);
        setBusy('bind');
        try {
          await callHost('select', { session_id: id });
          await loadBridge();
          setNotice({ ok: true, text: t('bindDone', { id }) });
        } catch (error) {
          setNotice({ ok: false, text: `${t('bindFailed')} ${error?.message ?? String(error)}` });
        } finally {
          setBusy(null);
        }
      };
      const onUnbind = async () => {
        setNotice(null);
        setBusy('unbind');
        try {
          await callHost('unselect', {});
          await loadBridge();
          setNotice({ ok: true, text: t('unbindDone') });
        } catch (error) {
          setNotice({ ok: false, text: `${t('bindFailed')} ${error?.message ?? String(error)}` });
        } finally {
          setBusy(null);
        }
      };
      const onDispatch = async ({ attempt_id, prompt, mode }) => {
        setNotice(null);
        setBusy('dispatch');
        try {
          const value = await callHost('dispatch', { attempt_id, prompt, mode });
          await loadBridge();
          setNotice({ ok: true, text: t('dispatchDone', { id: value.attempt_id }) });
        } catch (error) {
          setNotice({ ok: false, text: `${t('dispatchFailed')} ${error?.message ?? String(error)}` });
        } finally {
          setBusy(null);
        }
      };
      const onCancel = async attemptId => {
        setNotice(null);
        setBusy(attemptId);
        try {
          await callHost('cancel', { attempt_id: attemptId });
          await loadBridge();
          setNotice({ ok: true, text: t('cancelRequested') });
        } catch (error) {
          setNotice({ ok: false, text: `${t('dispatchFailed')} ${error?.message ?? String(error)}` });
        } finally {
          setBusy(null);
        }
      };

      return h('div', { className: 'sb-root' }, h('div', { className: 'sb-col' },
        h('header', { className: 'sb-head' },
          h('div', null,
            h('h1', { className: 'sb-title' }, t('title')),
            h('p', { className: 'sb-sub' }, t('intro')),
            h('div', { className: 'sb-meta' },
              h('span', { className: 'sb-chip' }, t('summary', { n: data.total, m: data.workspaceCount })),
              query.length > 0 ? h('span', { className: 'sb-chip' }, t('filtered', { n: shown })) : null,
              bridgeError === null
                ? h('span', { className: 'sb-chip' }, t('badgeBound'))
                : h('span', { className: 'sb-chip' }, t('unavailable')))),
          h('div', { className: 'sb-actions' },
            h('button', { className: 'sb-button', onClick: () => { void loadBridge(); } }, t('refresh')))),
        h('div', { className: 'sb-filter' },
          h('input', {
            className: 'sb-input', type: 'search', value: filter,
            placeholder: t('filterPlaceholder'), 'aria-label': t('filterPlaceholder'),
            onChange: event => setFilter(event.target.value),
          })),
        h('div', { className: 'sb-body' },
          h('div', { className: 'sb-groups' },
            groups.length === 0
              ? h('div', { className: 'sb-banner' }, query.length > 0 ? t('noMatches') : t('noWorkspaces'))
              : groups.map(group => h(WorkspaceGroup, {
                key: group.id ?? '*', group, t, selectedId, onSelect, boundId,
              }))),
          h(DetailCard, {
            row: detailRow, t, onOpen, notice, onBind,
            bindBusy: busy === 'bind', bound: boundId !== null && boundId === selectedId,
          })),
        bridgeError === null
          ? h(BridgeCard, { t, bridge, onUnbind, busy: busy === 'unbind' })
          : h('div', { className: 'sb-banner', 'data-kind': 'error' }, `${t('unavailable')} ${bridgeError}`),
        bridgeError === null
          ? h(DispatchCard, { t, bound, onDispatch, busy: busy === 'dispatch' })
          : null,
        bridgeError === null
          ? h(AttemptsCard, {
            t, attempts: bridge?.dispatch?.attempts ?? [], onCancel, busy,
          })
          : null));
    }

    function PanelIcon({ size, active }) {
      const dimension = Number.isFinite(size) ? size : 18;
      return h('svg', {
        viewBox: '0 0 24 24', width: dimension, height: dimension, 'aria-hidden': true,
        style: { display: 'block' },
        fill: 'none', stroke: 'currentColor', strokeWidth: active ? 1.7 : 1.4,
        strokeLinecap: 'round', strokeLinejoin: 'round',
        opacity: active ? 1 : 0.85,
      },
      h('rect', { x: 3, y: 4, width: 18, height: 16, rx: 3 }),
      h('line', { x1: 9, y1: 4, x2: 9, y2: 20 }),
      h('line', { x1: 12.5, y1: 9, x2: 17, y2: 9 }),
      h('line', { x1: 12.5, y1: 13, x2: 17, y2: 13 }),
      h('line', { x1: 12.5, y1: 17, x2: 15.5, y2: 17 }));
    }

    return {
      inject: ['slots', 'locale', 'sessions', 'workspaces', 'uiWorkspace'],
      apply(ctx) {
        ctx.effect(() => injectStyles(), `${NS}: stylesheet`);
        ctx.effect(() => ctx.locale.register(NS, { en, zh }), `${NS}: dictionaries`);
        checkDictionaryParity();
        const t = makeTranslate(ctx);
        const model = createModel(ctx);
        const openSession = id => ctx.uiWorkspace.openSession(id);
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist', id: PANEL_ID, order: PANEL_ORDER,
          label: () => t('nav'), locale: NS,
        }, PanelIcon));
        ctx.slots.inject('main', () => ctx.slots.register({
          name: 'main', key: PANEL_ID, locale: NS,
        }, () => h(Panel, { t, model, openSession })));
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
     * rendering the literal text "undefined" in the UI. `{n}` / `{id}` / `{m}`
     * placeholders are substituted from the optional params object.
     */
    function makeTranslate(ctx) {
      const bound = typeof ctx?.locale?.bind === 'function' ? ctx.locale.bind(NS) : null;
      return (key, params) => {
        if (typeof key !== 'string') return String(key);
        let value = bound ? bound(key) : undefined;
        if (typeof value !== 'string' || value.length === 0) {
          value = zh[key] ?? en[key];
        }
        if (value === undefined) {
          console.error(`${NS}: unknown locale key "${key}"`);
          return key;
        }
        if (params) {
          for (const [name, replacement] of Object.entries(params)) {
            value = value.split(`{${name}}`).join(String(replacement));
          }
        }
        return value;
      };
    }

    /**
     * Insert this package's stylesheet. Idempotent per document: a reload of
     * the Client run must not stack duplicate `<style>` tags, and the returned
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
