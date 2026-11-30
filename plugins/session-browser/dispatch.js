// The attempt lifecycle: one dispatch = one admitted prompt in the bound
// session, tracked to a terminal state with honest `drained` semantics.
//
// The artifacts are the documented mailbox contract, so every existing
// Conductor reader keeps working against a dispatch this plugin admitted:
//   `<attempt>.request.json`  — exclusive create; a second create refuses.
//   `<attempt>.running.json`  — the claim, renamed in the same call.
//   `<attempt>.state.json`    — the published facts (status, routes, counters).
//   `<attempt>.cancel`        — the cancellation signal file.
//   `<attempt>.error.log`     — the raw error, when one occurred.
//
// Rules this module keeps (DSH_PLUGIN_SPEC.md §3.3, §6):
//   * a restart never re-dispatches: a recovered running attempt is reported
//     `unknown` with `drained: false` and keeps its placeholder;
//   * requested and effective routes are both recorded, and a mismatch stops
//     the normal completion path before any prompt is admitted;
//   * `drained: true` is written only after the turn's end was observed.
import path from 'node:path';
import { BridgeError, LIMITS, describeError, nowSec, nowMs, stringOrNull, numberOrNull,
  writeJsonAtomic, writeJsonExclusive, readJson, writeTextAtomic, exchangeDirFor, projectRootFor } from './util.js';

const TERMINAL = new Set(['completed', 'failed', 'cancelled', 'unknown']);

export class Dispatcher {
  constructor({ ctx, binding, logger, revision }) {
    this.ctx = ctx;
    this.binding = binding;
    this.logger = logger;
    this.revision = revision;
    /** @type {Map<string, object>} */
    this.attempts = new Map();
    this.timer = null;
    this.stopped = false;
  }

  // ------------------------------------------------------------- inspection

  activeAttemptIdsOf(sessionId) {
    const ids = [];
    for (const attempt of this.attempts.values()) {
      if (attempt.session_id === sessionId && !TERMINAL.has(attempt.status)) ids.push(attempt.attempt_id);
    }
    return ids;
  }

  list() {
    return [...this.attempts.values()]
      .sort((left, right) => (right.admitted_at ?? 0) - (left.admitted_at ?? 0))
      .map(attempt => this.view(attempt));
  }

  view(attempt) {
    return {
      attempt_id: attempt.attempt_id,
      session_id: attempt.session_id,
      project_path: attempt.project_path,
      status: attempt.status,
      drained: attempt.drained === true,
      created_at: attempt.admitted_at ?? null,
      updated_at: attempt.updated_at ?? null,
      requested_route: attempt.requested_route ?? null,
      effective_route: attempt.effective_route ?? null,
      native_session_id: attempt.session_id,
      cancel_requested: attempt.cancel_requested === true,
      error: attempt.error ?? null,
      recovered: attempt.recovered === true,
      note: attempt.note ?? null,
    };
  }

  get(attemptId) {
    return this.attempts.get(attemptId) ?? null;
  }

  // ---------------------------------------------------------------- dispatch

  /**
   * Admit one task to the bound (or explicitly named) session.
   * @returns the attempt view.
   */
  async admit(request, { exchangeDirFor, projectRootFor }) {
    const attemptId = stringOrNull(request?.attempt_id);
    if (attemptId === null || !LIMITS.attempt_id.test(attemptId)) {
      throw new BridgeError('invalid_args',
        'attempt_id must match ' + String(LIMITS.attempt_id), { status: 400 });
    }
    const prompt = stringOrNull(request?.prompt);
    if (prompt === null || prompt.trim().length === 0) {
      throw new BridgeError('invalid_args', 'prompt must carry non-whitespace text', { status: 400 });
    }
    if (Buffer.byteLength(prompt, 'utf8') > LIMITS.max_prompt_bytes) {
      throw new BridgeError('invalid_args', `prompt exceeds ${LIMITS.max_prompt_bytes} bytes`, { status: 413 });
    }
    if (this.attempts.has(attemptId)) {
      throw new BridgeError('dispatch_unknown', '该尝试已存在，禁止重派',
        { status: 409, details: { attempt_id: attemptId } });
    }

    const controller = this.ctx.get('sessionController');
    if (!controller?.prompt) {
      throw new BridgeError('plugin_offline', 'session controller is unavailable in this Host', { status: 503 });
    }

    // The session: the bound one, or an explicitly named, still-bindable one.
    const bound = this.binding.current();
    const sessionId = stringOrNull(request?.session_id) ?? bound?.session_id ?? null;
    if (sessionId === null) {
      throw new BridgeError('binding_conflict', 'no bridge session is bound and no session_id was given',
        { status: 409 });
    }
    const row = this.catalog ? await this.catalog.rowOf(sessionId) : null;
    if (row && row.bindable !== true) {
      throw new BridgeError('binding_conflict',
        `session ${sessionId} is not bindable: ${row.blocked_reason ?? 'unknown'}`,
        { status: 409, details: { blocked_reason: row?.blocked_reason ?? null } });
    }
    if (row === null) {
      // Not in the visibility set: the session may be live-only. The prompt
      // path itself refuses an unknown session; nothing is guessed here.
      const live = this.ctx.get('sessions')?.get?.(sessionId);
      if (live === undefined) {
        throw new BridgeError('session_not_found', `session ${sessionId} is not visible to this Host`,
          { status: 404 });
      }
    }

    // The exchange directory: the explicit project when the caller names one,
    // else the project root of the session's own cwd. A missing root refuses.
    const sessionCwd = row?.cwd ?? (bound?.session_id === sessionId ? bound?.cwd ?? null : null);
    const projectPath = stringOrNull(request?.project_path)
      ?? row?.project_path
      ?? projectRootFor(sessionCwd);
    if (projectPath === null) {
      throw new BridgeError('invalid_args',
        'dispatch needs an explicit project_path or a session with a resolvable project root',
        { status: 400 });
    }
    const exchangeDir = exchangeDirFor(projectPath);
    if (exchangeDir === null) {
      throw new BridgeError('invalid_args', 'the exchange directory could not be resolved', { status: 400 });
    }

    const attempt = {
      attempt_id: attemptId,
      session_id: sessionId,
      project_path: projectPath,
      exchange_dir: exchangeDir,
      status: 'working',
      drained: false,
      admitted_at: nowMs(),
      updated_at: nowMs(),
      requested_route: {
        provider: stringOrNull(request?.provider) ?? bound?.requested_route?.provider ?? null,
        model: stringOrNull(request?.model) ?? bound?.requested_route?.model ?? null,
        reasoning_effort: request?.reasoning_effort === undefined
          ? (bound?.requested_route?.reasoning_effort ?? null)
          : request.reasoning_effort,
      },
      effective_route: null,
      cancel_requested: false,
      error: null,
      recovered: false,
      note: null,
      baseline_seq: null,
      observed_running: false,
      produced_events: false,
      state_written: false,
    };

    // --- the mailbox artifacts: exclusive create, then claim ----------------
    const requestFile = path.join(exchangeDir, `${attemptId}.request.json`);
    const runningFile = path.join(exchangeDir, `${attemptId}.running.json`);
    const payload = {
      version: 1,
      attempt_id: attemptId,
      cwd: row?.cwd ?? bound?.cwd ?? null,
      prompt,
      parent_session_id: sessionId,
      provider: attempt.requested_route.provider,
      model: attempt.requested_route.model,
      execution_options: { reasoning_effort: attempt.requested_route.reasoning_effort ?? null },
      dispatch_source: { host: 'session-browser', plugin_instance_id: this.revision.instance_id,
        request_id: stringOrNull(request?.request_id) ?? null },
    };
    const { promises: fs } = await import('node:fs');
    for (const existing of [requestFile, runningFile, path.join(exchangeDir, `${attemptId}.state.json`)]) {
      if (await fs.stat(existing).then(() => true, () => false)) {
        throw new BridgeError('dispatch_unknown', '该尝试已存在，禁止重派',
          { status: 409, details: { attempt_id: attemptId } });
      }
    }
    try {
      await writeJsonExclusive(requestFile, payload);
    } catch (error) {
      throw new BridgeError('dispatch_unknown', `the attempt request could not be written: ${describeError(error)}`,
        { status: 409 });
    }
    try {
      await fs.rename(requestFile, runningFile);
    } catch (error) {
      throw new BridgeError('dispatch_unknown', `the attempt could not be claimed: ${describeError(error)}`,
        { status: 409 });
    }
    this.attempts.set(attemptId, attempt);
    this.#trim();

    // --- requested route, then the effective one ---------------------------
    if (attempt.requested_route.provider && attempt.requested_route.model) {
      try {
        const selected = await controller.selectModel({
          sessionId,
          provider: attempt.requested_route.provider,
          model: attempt.requested_route.model,
          ...(attempt.requested_route.reasoning_effort === undefined || attempt.requested_route.reasoning_effort === null
            ? {} : { reasoningEffort: attempt.requested_route.reasoning_effort }),
        });
        attempt.effective_route = {
          provider: selected?.selected?.provider ?? attempt.requested_route.provider,
          model: selected?.selected?.model ?? attempt.requested_route.model,
          reasoning_effort: selected?.selected?.reasoningEffort ?? attempt.requested_route.reasoning_effort ?? null,
        };
        if (attempt.effective_route.provider !== attempt.requested_route.provider
          || attempt.effective_route.model !== attempt.requested_route.model) {
          // A silent downgrade is the bug class the specification forbids: stop
          // before admitting anything and report both routes.
          attempt.status = 'failed';
          attempt.drained = true;
          attempt.error = { code: 'route_mismatch', message: 'the effective route differs from the requested route',
            requested: attempt.requested_route, effective: attempt.effective_route };
          await this.#writeState(attempt);
          return this.view(attempt);
        }
      } catch (error) {
        attempt.status = 'failed';
        attempt.drained = true;
        attempt.error = { code: 'route_not_found', message: describeError(error) };
        await this.#writeState(attempt);
        return this.view(attempt);
      }
    }

    // --- admit the prompt ---------------------------------------------------
    // The controller's prompt admission takes a caller signal for the
    // round-trip; a fresh one per admission is torn down in `finally`.
    const admission = new AbortController();
    const admissionTimer = setTimeout(() => admission.abort(), 60_000);
    try {
      await controller.prompt({
        requestId: stringOrNull(request?.request_id) ?? `${attemptId}:${nowMs()}`,
        sessionId,
        mode: request?.mode === 'steer' ? 'steer' : 'queue',
        content: [{ type: 'text', text: prompt }],
      }, admission.signal);
    } catch (error) {
      attempt.status = 'failed';
      attempt.drained = true;
      attempt.error = { code: 'prompt_rejected', message: describeError(error) };
      await writeTextAtomic(path.join(exchangeDir, `${attemptId}.error.log`),
        `${new Date().toISOString()} prompt admission failed\n${describeError(error)}\n`);
      await this.#writeState(attempt);
      return this.view(attempt);
    } finally {
      clearTimeout(admissionTimer);
    }

    const session = this.ctx.get('sessions')?.get?.(sessionId);
    attempt.baseline_seq = numberOrNull(session?.seq) ?? null;
    await this.#writeState(attempt);
    this.#ensureTimer();
    return this.view(attempt);
  }

  // ------------------------------------------------------------------ cancel

  async cancel(attemptId) {
    const attempt = this.attempts.get(stringOrNull(attemptId) ?? '');
    if (attempt === undefined) {
      throw new BridgeError('operation_unknown', `attempt ${attemptId} is not tracked by this activation`,
        { status: 404 });
    }
    if (TERMINAL.has(attempt.status)) return this.view(attempt);
    attempt.cancel_requested = true;
    attempt.updated_at = nowMs();
    try {
      const { promises: fs } = await import('node:fs');
      await fs.mkdir(attempt.exchange_dir, { recursive: true });
      await fs.writeFile(path.join(attempt.exchange_dir, `${attempt.attempt_id}.cancel`), '');
    } catch (error) {
      this.logger?.warn?.(`session-browser cancel signal for ${attempt.attempt_id}: ${describeError(error)}`);
    }
    if (attempt.status === 'working') attempt.status = 'cancelling';
    await this.#writeState(attempt);
    return this.view(attempt);
  }

  // ------------------------------------------------------------- observation

  #ensureTimer() {
    if (this.timer !== null || this.stopped) return;
    this.timer = setInterval(() => { void this.#tick(); }, 1000);
    this.timer.unref?.();
  }

  async #tick() {
    const pending = [...this.attempts.values()].filter(attempt => !TERMINAL.has(attempt.status));
    if (pending.length === 0) {
      if (this.timer !== null) { clearInterval(this.timer); this.timer = null; }
      return;
    }
    for (const attempt of pending) {
      try { await this.#observe(attempt); }
      catch (error) {
        this.logger?.warn?.(`session-browser observe ${attempt.attempt_id}: ${describeError(error)}`);
      }
    }
  }

  async #observe(attempt) {
    const agents = this.ctx.get('agents');
    const store = this.ctx.get('sessions');
    const agent = agents?.get ? agents.get(attempt.session_id) : undefined;
    const live = store?.get ? store.get(attempt.session_id) : undefined;

    if (agent?.status === 'running') attempt.observed_running = true;
    const seq = numberOrNull(live?.seq);
    if (seq !== null && attempt.baseline_seq !== null && seq > attempt.baseline_seq) {
      attempt.produced_events = true;
    }

    // The inbox projection is the authoritative "the prompt is still queued"
    // signal; a queued prompt is not a finished turn. The projections read
    // takes a caller signal like every other controller method.
    let inboxPending = false;
    try {
      const controller = this.ctx.get('sessionController');
      if (controller?.projections) {
        const projections = await controller.projections(
          { sessionId: attempt.session_id },
          AbortSignal.timeout(5000),
        );
        const nextTurn = projections?.values?.inbox?.['next-turn'];
        inboxPending = Array.isArray(nextTurn) && nextTurn.length > 0;
      }
    } catch { /* a projection miss never decides a terminal state */ }

    // The turn's end was observed: the agent stopped, nothing is queued, and
    // the session either ran or produced events after admission.
    const turnEnded = agent?.status !== 'running' && !inboxPending
      && (attempt.observed_running === true || attempt.produced_events === true);

    if (turnEnded) {
      if (live === undefined && agent === undefined) {
        // Neither a live Agent nor an attached Session: the end was never
        // observed, so the outcome stays unknown with its placeholder.
        attempt.status = 'unknown';
        attempt.drained = false;
        attempt.note = 'the session left this process before the turn end was observed';
      } else if (attempt.cancel_requested) {
        attempt.status = 'cancelled';
        attempt.drained = true;
      } else {
        attempt.status = 'completed';
        attempt.drained = true;
      }
      attempt.updated_at = nowMs();
      await this.#writeState(attempt);
      return;
    }

    if (live === undefined && agent === undefined && attempt.observed_running) {
      attempt.status = 'unknown';
      attempt.drained = false;
      attempt.note = 'the session left this process before the turn end was observed';
      attempt.updated_at = nowMs();
      await this.#writeState(attempt);
    }
  }

  async #writeState(attempt) {
    const state = {
      version: 1,
      attempt_id: attempt.attempt_id,
      status: attempt.status,
      owner: 'session-browser',
      plugin_revision: this.revision.hash,
      updated_at: nowSec(),
      native_session_id: attempt.session_id,
      project_path: attempt.project_path,
      requested_options: attempt.requested_route,
      effective_options: attempt.effective_route,
      drained: attempt.drained === true,
      cancel_requested: attempt.cancel_requested === true,
      recovered: attempt.recovered === true,
      pending_approval_ids: [],
      ...(attempt.error ? { error: attempt.error } : {}),
      ...(attempt.note ? { note: attempt.note } : {}),
    };
    try {
      await writeJsonAtomic(path.join(attempt.exchange_dir, `${attempt.attempt_id}.state.json`), state);
      attempt.state_written = true;
    } catch (error) {
      this.logger?.warn?.(`session-browser state for ${attempt.attempt_id}: ${describeError(error)}`);
    }
  }

  // ---------------------------------------------------------------- recovery

  /**
   * After a restart, every running attempt this plugin admitted is reported
   * `unknown` with its placeholder kept. Nothing is re-dispatched and no
   * native handle is claimed to be recovered.
   */
  async recover(exchangeDirs) {
    const { promises: fs } = await import('node:fs');
    for (const dir of exchangeDirs) {
      let files;
      try { files = await fs.readdir(dir); } catch { continue; }
      for (const file of files) {
        if (!file.endsWith('.running.json')) continue;
        const attemptId = file.slice(0, -'.running.json'.length);
        if (!LIMITS.attempt_id.test(attemptId) || this.attempts.has(attemptId)) continue;
        const request = await readJson(path.join(dir, file));
        if (request?.dispatch_source?.host !== 'session-browser') continue;
        const sessionId = stringOrNull(request.parent_session_id);
        if (sessionId === null) continue;

        // A terminal state on disk is a fact, not a placeholder: adopt it
        // instead of reporting unknown for an attempt that already finished.
        const stored = await readJson(path.join(dir, `${attemptId}.state.json`));
        const terminal = ['completed', 'failed', 'cancelled', 'unknown'].includes(stored?.status);
        const attempt = {
          attempt_id: attemptId,
          session_id: sessionId,
          project_path: stringOrNull(request.cwd),
          exchange_dir: dir,
          status: terminal ? stored.status : 'unknown',
          drained: terminal ? stored.drained === true : false,
          admitted_at: null,
          updated_at: nowMs(),
          requested_route: {
            provider: stringOrNull(request.provider),
            model: stringOrNull(request.model),
            reasoning_effort: request.execution_options?.reasoning_effort ?? null,
          },
          effective_route: terminal ? stored.effective_options ?? null : null,
          cancel_requested: false,
          error: terminal ? stored.error ?? null : null,
          recovered: true,
          note: terminal ? (stored.note ?? 'recovered from the published state file')
            : 'recovered after a plugin restart; the native handle was not re-attached and nothing was re-dispatched',
          baseline_seq: null,
          observed_running: false,
          produced_events: false,
          state_written: false,
        };
        this.attempts.set(attemptId, attempt);
        this.logger?.info?.(`session-browser: recovered attempt ${attemptId} as ${attempt.status}`);
      }
    }
    this.#trim();
  }

  #trim() {
    if (this.attempts.size <= LIMITS.max_tracked_attempts) return;
    const terminal = [...this.attempts.values()]
      .filter(attempt => TERMINAL.has(attempt.status))
      .sort((left, right) => (right.updated_at ?? 0) - (left.updated_at ?? 0));
    for (const attempt of terminal.slice(LIMITS.max_tracked_attempts)) {
      this.attempts.delete(attempt.attempt_id);
    }
  }

  async dispose() {
    this.stopped = true;
    if (this.timer !== null) { clearInterval(this.timer); this.timer = null; }
  }
}
