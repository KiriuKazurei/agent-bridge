// The session snapshot: one row per visible session, with the role, state,
// bindability and blockers the Conductor side needs before it may bind a
// session (DSH_PLUGIN_SPEC.md §5.4).
//
// Sources, in order of authority:
//   * `sessionQuery.listSessions()` — the visibility authority (attached and
//     persisted sessions, `{ header, formatStatus }` records).
//   * `workspaceRegistry` — grouping (`list()` with ordered `sessionIds`) and
//     the registry-global `archivedSessionIds` / `pinnedSessionIds`.
//   * `sessionProjectionCache` — title and list metadata without activating
//     an Agent; a missing projection is a missing column, never a guess.
//   * `sessions` / `agents` — live attachment and running state.
//   * the approval observer — pending native approvals per session.
//
// Role follows native facts only: a subagent or a session with a parent is an
// execution child; the bound bridge session is the execution parent; anything
// that cannot be established is `other` — a chat title never decides a role.

const stringOrNull = value => (typeof value === 'string' && value.length > 0 ? value : null);
const numberOrNull = value => (Number.isFinite(value) ? value : null);

/** Cached projection values for one header, or an empty object. */
function projectionsOf(projectionCache, header) {
  try {
    const snapshot = projectionCache?.cachedSnapshot
      ? (projectionCache.cachedSnapshot(header) ?? projectionCache.cachedPredecessorTitle?.(header))
      : undefined;
    return snapshot?.values ?? {};
  } catch {
    return {};
  }
}

export class SessionCatalog {
  constructor({ ctx, binding, attempts, approvals }) {
    this.ctx = ctx;
    this.binding = binding;
    this.attempts = attempts;
    this.approvals = approvals;
  }

  /**
   * Build the full snapshot.
   * @param signal - caller cancellation.
   * @returns `{ revision, generated_at, workspaces, sessions }` in the shape
   *   the specification names for a sessions snapshot, plus the grouping and
   *   display columns the panel needs.
   */
  async snapshot(signal) {
    const ctx = this.ctx;
    const registry = ctx.get('workspaceRegistry');
    const query = ctx.get('sessionQuery');
    const projectionCache = ctx.get('sessionProjectionCache');
    const store = ctx.get('sessions');
    const agents = ctx.get('agents');

    // --- workspaces, in durable registry order -----------------------------
    const workspaces = [];
    const workspaceOfSession = new Map();
    if (registry?.list) {
      for (const entity of registry.list()) {
        const id = stringOrNull(entity.id);
        const workspacePath = stringOrNull(entity.path);
        if (id === null && workspacePath === null) continue;
        const sessionIds = Array.isArray(entity.sessionIds) ? entity.sessionIds.map(String) : [];
        workspaces.push({
          id: id ?? workspacePath,
          path: workspacePath,
          title: stringOrNull(entity.title) ?? workspacePath,
          sessionIds,
        });
        for (const sessionId of sessionIds) workspaceOfSession.set(sessionId, id ?? workspacePath);
      }
    }
    const archived = new Set((registry?.archivedSessionIds ?? []).map(String));
    const pinnedOrder = (registry?.pinnedSessionIds ?? []).map(String);
    const pinned = new Set(pinnedOrder);

    // --- visible session records -------------------------------------------
    /** @type {Map<string, { header: any, formatStatus?: string }>} */
    const records = new Map();
    if (query?.listSessions) {
      for (const record of await query.listSessions(signal)) {
        const id = stringOrNull(record?.header?.id);
        if (id !== null) records.set(id, record);
      }
    } else {
      // No session-query provider: the durable store is the same visibility
      // source, without the live-attachment merge.
      const persistence = ctx.get('sessionPersistence');
      if (persistence?.list) {
        for (const snapshot of await persistence.list({ signal })) {
          const header = snapshot?.header ?? snapshot ?? {};
          const id = stringOrNull(header.id);
          if (id !== null) records.set(id, { header, formatStatus: snapshot?.formatStatus });
        }
      }
    }

    const bound = this.binding.current();
    const sessions = [];
    for (const [id, record] of records) {
      const header = record.header ?? {};
      const live = store?.get ? store.get(id) : undefined;
      const agent = agents?.get ? agents.get(id) : undefined;
      const running = agent?.status === 'running';
      const projections = projectionsOf(projectionCache, header);
      const metadata = projections.sessionListMetadata ?? {};
      const createdAt = numberOrNull(header.createdAt);
      const lastPromptAt = numberOrNull(metadata.lastPromptAt);
      const pending = this.approvals.pendingOf(id);

      let role = 'other';
      if (header.origin === 'subagent' || stringOrNull(header.parentSession) !== null) role = 'execution_child';
      else if (bound?.session_id === id) role = 'execution_parent';

      let state = 'idle';
      if (running) state = 'working';
      else if (pending.ids.length > 0) state = 'awaiting_approval';
      else if (live === undefined) state = 'closed';

      // Bindability follows native facts: a child session never binds, an
      // archived session is hidden from every grouping surface, and a session
      // without a cwd cannot be validated against a project root.
      let blockedReason = null;
      if (role === 'execution_child') blockedReason = 'subagent or child session';
      else if (archived.has(id)) blockedReason = 'archived';
      else if (stringOrNull(header.cwd) === null) blockedReason = 'no cwd recorded';

      sessions.push({
        session_id: id,
        native_parent_session_id: stringOrNull(header.parentSession),
        project_path: null, // filled below, once the workspace is known
        cwd: stringOrNull(header.cwd),
        workspace_id: workspaceOfSession.get(id) ?? null,
        role,
        state,
        bindable: blockedReason === null,
        blocked_reason: blockedReason,
        active_attempt_ids: this.attempts.activeAttemptIdsOf(id),
        pending_approval_ids: pending.ids,
        title: stringOrNull(projections.title),
        updated_at: Math.max(createdAt ?? 0, lastPromptAt ?? 0) || null,
        created_at: createdAt,
        running,
        live: live !== undefined,
        blank: metadata.blank === true,
        archived: archived.has(id),
        pinned: pinned.has(id),
        origin: stringOrNull(header.origin),
        format_status: stringOrNull(record.formatStatus) ?? 'current',
      });
    }

    // Sessions that exist only in memory (created, not yet persisted) still
    // belong in the browser and in the Bridge's view.
    if (store?.list && query?.listSessions) {
      for (const session of store.list()) {
        const id = stringOrNull(session?.id);
        if (id === null || records.has(id)) continue;
        const header = session.header ?? {};
        const agent = agents?.get ? agents.get(id) : undefined;
        const running = agent?.status === 'running';
        const cwd = stringOrNull(header.cwd);
        const createdAt = numberOrNull(header.createdAt);
        let role = 'other';
        if (header.origin === 'subagent' || stringOrNull(header.parentSession) !== null) role = 'execution_child';
        else if (bound?.session_id === id) role = 'execution_parent';
        let blockedReason = null;
        if (role === 'execution_child') blockedReason = 'subagent or child session';
        else if (archived.has(id)) blockedReason = 'archived';
        else if (cwd === null) blockedReason = 'no cwd recorded';
        sessions.push({
          session_id: id,
          native_parent_session_id: stringOrNull(header.parentSession),
          project_path: null,
          cwd,
          workspace_id: workspaceOfSession.get(id) ?? null,
          role,
          state: running ? 'working' : 'idle',
          bindable: blockedReason === null,
          blocked_reason: blockedReason,
          active_attempt_ids: this.attempts.activeAttemptIdsOf(id),
          pending_approval_ids: [],
          title: null,
          updated_at: createdAt,
          created_at: createdAt,
          running,
          live: true,
          blank: true,
          archived: archived.has(id),
          pinned: pinned.has(id),
          origin: stringOrNull(header.origin),
          format_status: 'current',
        });
      }
    }

    // The workspace each session was grouped into names its project path.
    const workspaceById = new Map(workspaces.map(entry => [entry.id, entry]));
    for (const session of sessions) {
      const workspace = session.workspace_id === null ? null : workspaceById.get(session.workspace_id) ?? null;
      session.project_path = workspace?.path ?? null;
    }

    sessions.sort((left, right) => (right.updated_at ?? 0) - (left.updated_at ?? 0));
    const revision = contentRevision(sessions);
    return { revision, generated_at: Math.floor(Date.now() / 1000), workspaces, sessions };
  }
}

/** Content revision of the session list: stable while the rows are unchanged. */
function contentRevision(sessions) {
  // A local, dependency-free digest over the rows' identity-bearing fields.
  let acc = 0;
  for (const session of sessions) {
    const line = `${session.session_id}|${session.state}|${session.role}|${session.bindable}|${session.updated_at ?? ''}|${session.active_attempt_ids.join(',')}`;
    for (let index = 0; index < line.length; index += 1) acc = (acc * 31 + line.charCodeAt(index)) | 0;
  }
  return `sb:${(acc >>> 0).toString(16)}:${sessions.length}`;
}
