// The bridge session binding: which session the Bridge selected, and the
// requested route frozen with it.
//
// The binding is plugin-owned state, not a second task state machine: it
// records the selection and the requested route, and it is published in the
// discovery file so the Bridge can read it back and persist it through its own
// guarded path (conductor_dsh_configure / routes CAS). The plugin never writes
// the Conductor ledger, never dispatches on its own, and never changes an
// existing attempt.
import path from 'node:path';
import { BridgeError, stringOrNull, numberOrNull, nowSec } from './util.js';

export class Binding {
  constructor({ logger }) {
    this.logger = logger;
    /** @type {{ session_id: string, cwd: string|null, role: string, selected_at: number, requested_route: object, recovered: boolean }|null} */
    this.value = null;
  }

  current() {
    return this.value;
  }

  /**
   * Bind one session. The caller has already established bindability from the
   * snapshot; this records the selection and the requested route.
   * @param row - the snapshot row for the session.
   * @param route - `{ provider?, model?, reasoning_effort? }`; omitted fields
   *   keep the session's own selection.
   */
  select(row, route = {}) {
    if (!row || row.bindable !== true) {
      throw new BridgeError('binding_conflict',
        `session ${row?.session_id ?? '?'} is not bindable: ${row?.blocked_reason ?? 'unknown reason'}`,
        { status: 409, details: { blocked_reason: row?.blocked_reason ?? null } });
    }
    this.value = {
      session_id: row.session_id,
      cwd: row.cwd ?? null,
      role: row.role,
      selected_at: nowSec(),
      requested_route: {
        provider: stringOrNull(route.provider),
        model: stringOrNull(route.model),
        reasoning_effort: route.reasoning_effort === undefined ? undefined
          : (route.reasoning_effort === null ? null : stringOrNull(route.reasoning_effort)),
      },
      recovered: false,
    };
    this.logger?.info?.(`session-browser: bound bridge session ${this.value.session_id}`);
    return this.value;
  }

  unselect() {
    const previous = this.value;
    this.value = null;
    return previous;
  }

  /**
   * Adopt the binding a previous activation published, when the discovery
   * file still names a session that exists. The recovered binding is marked
   * so no consumer mistakes it for a fresh selection.
   * @param exists - may return a promise; an absent session refuses recovery.
   */
  async recover(previous, exists) {
    if (!previous || typeof previous.session_id !== 'string') return null;
    if (!(await exists(previous.session_id))) return null;
    this.value = {
      session_id: previous.session_id,
      cwd: stringOrNull(previous.cwd),
      role: stringOrNull(previous.role) ?? 'execution_parent',
      selected_at: numberOrNull(previous.selected_at) ?? nowSec(),
      requested_route: previous.requested_route ?? {},
      recovered: true,
    };
    return this.value;
  }

  /** The view published in the discovery file and returned by `hello`. */
  view() {
    if (this.value === null) return null;
    return {
      session_id: this.value.session_id,
      cwd: this.value.cwd,
      role: this.value.role,
      selected_at: this.value.selected_at,
      recovered: this.value.recovered === true,
      requested_route: this.value.requested_route ?? {},
    };
  }
}

/**
 * Resolve the exchange directory for one dispatch: the explicit project path
 * when the caller names it, else the project root of the bound session's cwd.
 * A missing root is a refusal, never a silent fallback to the process cwd.
 */
export function resolveExchangeDir(exchangeDirFor, projectRootFor, { projectPath, cwd }) {
  const explicit = stringOrNull(projectPath);
  if (explicit !== null) {
    const root = path.resolve(explicit);
    return exchangeDirFor(root);
  }
  const fromSession = stringOrNull(cwd);
  if (fromSession === null) {
    throw new BridgeError('invalid_args',
      'dispatch needs an explicit project_path or a bound session with a cwd',
      { status: 400 });
  }
  return exchangeDirFor(projectRootFor(fromSession));
}
