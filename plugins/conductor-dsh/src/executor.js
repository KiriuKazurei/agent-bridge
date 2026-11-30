// Native execution. One claimed attempt equals exactly one native dispatch:
// facts are published from observed Session events, the requested route and the
// effective route are recorded separately, and a terminal fact is only published
// after the native handle has actually drained.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import { createUserMessage } from '@deepseek-ai/dsh-llm';
import { SessionId } from '@deepseek-ai/dsh-session';
import { BridgeError, nowSec, readJson, bridgeError, describeError } from './util.js';

const PROMPT_PREFIX = '主控已完成计划，并将在执行结束后独立验收。请执行本次任务，保留原生工具和审批，不重复派发规划/审查流程。\n\n';

/** Tool-call progress derived from durable events. Never a percentage. */
export function nativeProgress(events, now = Date.now() / 1000) {
  const pending = new Map();
  let calls = 0, results = 0;
  for (const event of events) {
    if (event.type === 'tool/call') {
      calls++;
      let args = event.data.arguments;
      try { if (typeof args === 'string') args = JSON.parse(args); } catch { args = {}; }
      pending.set(event.data.callId, {
        tool_name: event.data.name,
        started_at: event.time / 1000,
        timeout_seconds: Number.isFinite(args?.timeoutMs) && args.timeoutMs > 0 ? args.timeoutMs / 1000 : null,
      });
    } else if (event.type === 'tool/result') {
      results++;
      pending.delete(event.data.message.toolCallId);
    }
  }
  const current = pending.values().next().value;
  const elapsed = current ? Math.max(0, now - current.started_at) : 0;
  return {
    native_tool_calls: calls,
    native_tool_results: results,
    native_progress: {
      last_event_at: events.at(-1)?.time / 1000 || null,
      pending_tools: pending.size,
      current_tool: current ? {
        ...current, elapsed_seconds: Math.floor(elapsed),
        overdue: current.timeout_seconds !== null && elapsed > current.timeout_seconds,
      } : null,
    },
  };
}

/**
 * Classify an upstream failure for routing/backoff decisions. A revision is
 * published with the result so a later re-audit can tell which rules produced
 * an historical classification.
 */
export function classifyFailure(message, now = Date.now() / 1000) {
  const text = String(message).toLowerCase();
  const flattened = text.replaceAll('\\"', '"');
  const primary = flattened.match(/(?:^|\b(?:llmerror|httperror|http))\s*:?\s*([45]\d{2})(?=[:\s]|$)/)?.[1];
  const rejected = flattened.includes('invalid_request_error') && flattened.includes('request illegal')
    && /upstream_code["\s:=]+11140(?!\d)/.test(flattened);
  const failure_class = /qoder_model_busy|model_busy|model (is )?busy/.test(text) ? 'model_busy'
    : primary === '403' ? rejected ? 'upstream_request_rejected' : 'upstream_denied'
    : /(?<!\d)429(?!\d)|rate_limit|call_count_limit/.test(text) ? 'rate_limited'
    : /^\s*(?:llmerror\s*:\s*)?no adapter registered for provider\s+["'][^"']+["'](?:\s|$)/.test(flattened) || /does not support reasoning|unsupported reasoning|reasoningeffort|exact provider and model|has no configured model/.test(text) ? 'configuration'
    : /(?<!\d)(?:503|502|504)(?!\d)|econnreset|etimedout|connection reset|service unavailable/.test(text) ? 'transport'
    : /(?<!\d)403(?!\d)/.test(flattened) && rejected ? 'upstream_request_rejected'
    : /(?<!\d)403(?!\d)/.test(flattened) ? 'upstream_denied' : 'executor';
  const match = String(message).replaceAll('\\"', '"').match(/retryAfterSeconds["\s:=]+(\d+)/i);
  const result = {
    failure_class,
    classifier_revision: '2026-10-27.1',
    retry_after: match ? Math.min(3600, Number(match[1])) : ['model_busy', 'rate_limited'].includes(failure_class) ? 30 : 0,
  };
  const reset = flattened.match(/\breset_at["\s:=]+(\d+)/i);
  if (failure_class === 'rate_limited' && reset) {
    const stamp = Number(reset[1]), deadline = stamp >= 1e12 ? stamp / 1000 : stamp;
    if (deadline > now) {
      result.retry_at = Math.max(deadline, now + result.retry_after);
      result.retry_after = Math.ceil(result.retry_at - now);
    }
  }
  return result;
}

export class Executor {
  constructor({ ctx, config, binding, mailbox, budget, identity, health, logger, approvals, onEvent }) {
    this.ctx = ctx;
    this.config = config;
    this.binding = binding;
    this.mailbox = mailbox;
    this.budget = budget;
    this.identity = identity;
    this.health = health;
    this.logger = logger;
    this.approvals = approvals;
    this.onEvent = onEvent ?? (() => {});
    this.active = new Map();
    this.pumping = false;
    this.stopped = false;
  }

  get project() { return this.binding.root; }

  /**
   * The session rows this executor owns for the control plane: the project root
   * and its own task worktrees only. A foreign cwd is never folded in, and an
   * active attempt is attributed to the session that actually holds it — a
   * second attempt in the same project does not inherit another session's id.
   */
  sessionsSnapshot() {
    const root = path.resolve(this.project);
    const rows = [];
    for (const agent of this.ctx.agents.list()) {
      const cwd = agent?.session?.header?.cwd;
      if (typeof cwd !== 'string' || !cwd) continue;
      const resolved = path.resolve(cwd);
      const relative = path.relative(root, resolved);
      const inside = resolved === root || relative === ''
        || (!relative.startsWith('..') && !path.isAbsolute(relative)
          && relative.split(path.sep)[0] === '.conductor' && relative.split(path.sep)[1] === 'worktrees');
      if (!inside) continue;
      const pending = this.approvals?.pendingOf?.(agent.id) ?? { ids: [] };
      const attempts = [];
      let dispatchSource = null;
      for (const [attempt, entry] of this.active) {
        if (entry?.agent?.id !== agent.id && entry?.agent !== agent) continue;
        attempts.push(attempt);
        if (dispatchSource === null && entry?.provenance && typeof entry.provenance === 'object') {
          dispatchSource = entry.provenance;
        }
      }
      const header = agent.session.header ?? {};
      const role = header.origin === 'subagent' || typeof header.parentSession === 'string'
        ? 'execution_child'
        : this.binding?.bound?.dsh_parent_session === agent.id ? 'execution_parent' : 'other';
      rows.push({
        session_id: agent.id,
        native_parent_session_id: typeof header.parentSession === 'string' ? header.parentSession : null,
        project_path: root,
        cwd,
        role,
        state: pending.ids.length > 0 ? 'awaiting_approval'
          : agent.status === 'running' ? 'working'
            : agent.status === 'idle' ? 'idle' : 'unknown',
        bindable: role !== 'execution_child',
        blocked_reason: role === 'execution_child' ? 'subagent or child session' : null,
        active_attempt_ids: attempts,
        pending_approval_ids: pending.ids,
        dispatch_source: dispatchSource,
      });
    }
    return rows;
  }

  /**
   * One native dispatch for one claimed attempt. Never retried here: a failure
   * publishes facts and lets the core decide about a bounded retry.
   */
  async execute(request, controller) {
    const attempt = request.attempt_id;
    let handle, offError = () => {}, offApproval = () => {}, failure, completion;
    let reasoningEffort, dispatched = false;
    const requested = { provider: request.provider ?? null, model: request.model ?? null,
      reasoning_effort: request.execution_options?.reasoning_effort ?? null };
    let nativeMeta = {
      attempt_id: attempt, provider: requested.provider, model: requested.model,
      requested_route: requested, effective_route: null,
      native_tool_calls: 0, native_retries: null,
    };
    const entry = this.active.get(attempt);
    try {
      const cwd = await fs.realpath(request.cwd);
      const relative = path.relative(this.project, cwd);
      if (relative && !(relative.startsWith('.conductor' + path.sep + 'worktrees' + path.sep))) {
        throw bridgeError('invalid_args', 'cwd is not the project or an owned task worktree',
          { source: 'plugin', status: 400, details: { attempt } });
      }
      const parent = this.ctx.agents.get(request.parent_session_id);
      if (!parent || await fs.realpath(parent.session.header.cwd) !== this.project) {
        throw bridgeError('not_owner', 'the configured native parent session is unavailable or belongs to another project',
          { source: 'plugin', status: 403, details: { attempt, parent_session_id: request.parent_session_id } });
      }
      if (!request.provider || !request.model) throw bridgeError('route_not_found', 'exact provider and model are required', { status: 422 });
      let options = request.execution_options;
      if (options === undefined) {
        // Legacy requests may still carry the temporary project-level patch.
        try { options = { reasoning_effort: JSON.parse(await fs.readFile(path.join(this.project, '.conductor/dsh-options.json'), 'utf8')).reasoningEffort }; }
        catch (error) { if (error.code !== 'ENOENT') throw error; options = {}; }
      }
      reasoningEffort = options.reasoning_effort ?? undefined;
      if (reasoningEffort !== undefined && (typeof reasoningEffort !== 'string' || !reasoningEffort.trim())) {
        throw bridgeError('unsupported_option', 'reasoning_effort must be omitted, null, or a non-empty native effort identifier', { status: 422 });
      }
      const cooling = this.budget.cooling(request.provider, request.model);
      if (cooling) throw Error(`model_busy retryAfterSeconds=${Math.ceil(cooling.retry_at - nowSec())}`);

      handle = await this.ctx.agents.create({
        sessionId: SessionId(`session-${randomUUID()}`), parentAgent: parent, signal: controller.signal,
        meta: { cwd, parentSession: parent.id, origin: 'subagent', agentPreset: 'standard' },
        setup: async agentCtx => { await this.ctx.get('agentPresets').mount(agentCtx, 'standard'); },
        agentOptions: {
          provider: request.provider, model: request.model,
          ...(reasoningEffort === undefined ? {} : { reasoningEffort }),
        },
      });
      const agent = handle.agent;
      this.binding.bound.dsh_parent_session = parent.id;
      offError = agent.ctx.on('agent/error', ({ error }) => { failure = failure ?? error; });
      const cancel = () => agent.cancel({ kind: 'user' });
      controller.signal.addEventListener('abort', cancel, { once: true });

      // Approvals are durable Session events; the bridge owns their correlation.
      const observe = () => {
        const events = agent.session.snapshotEvents();
        const effective = events.filter(event => event.type === 'request/header').at(-1)?.data?.header?.config;
        nativeMeta = {
          ...nativeMeta, ...nativeProgress(events), native_session_id: agent.id,
          effective_options: effective ? { provider: effective.provider ?? null, model: effective.model ?? null,
            reasoning_effort: effective.reasoningEffort ?? null } : null,
          effective_route: effective ? {
            provider: effective.provider ?? null, model: effective.model ?? null,
            reasoning_effort: effective.reasoningEffort ?? null,
          } : null,
        };
        const pending = this.approvals?.pendingOf?.(agent.id) ?? { ids: [], items: [] };
        return this.mailbox.report(attempt, pending.ids.length ? 'blocked' : 'working', {
          ...nativeMeta, pending_approval_ids: pending.ids, pending_approvals: pending.items,
        });
      };
      if (entry) { entry.observe = observe; entry.agent = agent; }
      offApproval = agent.ctx.on('session/event', (session, event) => {
        if (session !== agent.session) return;
        if (event.type === 'approval/asked' || event.type === 'approval/decided') void observe();
      });
      try {
        controller.signal.throwIfAborted();
        await observe();
        // Claimed-once discipline: a re-observation never follows up again.
        if (!dispatched) {
          dispatched = true;
          agent.followup(createUserMessage({
            source: { kind: 'conductor', form: 'relay' },
            content: [{ type: 'text', text: PROMPT_PREFIX + request.prompt }],
          }));
        }
        await agent.whenIdle();
        controller.signal.throwIfAborted();
        if (failure) throw failure;
        const events = agent.session.snapshotEvents();
        const end = events.filter(event => event.type === 'turn/end').at(-1);
        if ((this.approvals?.pendingOf?.(agent.id)?.ids.length ?? 0) > 0) throw Error('a native approval is still pending');
        if (end?.data?.reason?.kind !== 'completed') throw Error('native turn did not complete');
        const header = events.filter(event => event.type === 'request/header').at(-1)?.data?.header?.config;
        if (header?.provider !== request.provider || header?.model !== request.model) {
          // A silent downgrade must never look like a success.
          throw bridgeError('route_not_found', 'effective model/provider did not match the requested route',
            { status: 422, details: { requested, effective: { provider: header?.provider, model: header?.model } } });
        }
        if (reasoningEffort !== undefined && header?.reasoningEffort !== reasoningEffort) {
          throw bridgeError('unsupported_option', 'effective reasoningEffort did not match the requested route',
            { status: 422, details: { requested_effort: reasoningEffort, effective_effort: header?.reasoningEffort ?? null } });
        }
        completion = { native_session_id: agent.id, provider: header.provider, model: header.model, effective_route: {
          provider: header.provider, model: header.model, reasoning_effort: header.reasoningEffort ?? null } };
      } finally {
        offApproval();
        offApproval = () => {};
        controller.signal.removeEventListener('abort', cancel);
      }
    } catch (error) {
      failure = error;
      if (classifyFailure(String(error)).failure_class === 'configuration') {
        const llm = this.ctx.get('llm');
        if (llm?.listModels) {
          try { nativeMeta.available_models = (await llm.listModels(request.provider)).map(({ id, name }) => ({ id, name })); }
          catch (catalogError) { nativeMeta.model_catalog_error = describeError(catalogError); }
        }
      }
    } finally {
      if (entry) delete entry.observe;
      offError();
      if (handle) {
        nativeMeta.native_session_id = handle.agent.id;
        try {
          const events = handle.agent.session.snapshotEvents();
          const effective = events.filter(event => event.type === 'request/header').at(-1)?.data?.header?.config;
          const retries = events.filter(event => event.type === 'request/retry').length;
          nativeMeta = { ...nativeMeta, ...nativeProgress(events), native_retries: retries || null,
            effective_route: nativeMeta.effective_route ?? (effective ? { provider: effective.provider ?? null,
              model: effective.model ?? null, reasoning_effort: effective.reasoningEffort ?? null } : null) };
        } catch { nativeMeta.native_tool_calls = null; }
      }
      // Drain evidence: only a confirmed dispose may publish a terminal state.
      let disposed = false;
      try { await handle?.dispose(); disposed = true; }
      catch (error) {
        await this.mailbox.report(attempt, 'unknown', { ...nativeMeta, error: describeError(error), drained: false,
          dispose_unconfirmed: true });
        this.onEvent('attempt.observed', { attempt_id: attempt, native_session_id: nativeMeta.native_session_id ?? null,
          status: 'unknown', reason: 'dispose_unconfirmed' });
        return;
      }
      if (!handle) disposed = true; // failed before any native handle existed
      if (!failure && completion && disposed) {
        // Four gates stay distinct (spec section 3.3): this state is the native
        // execution fact. Delivery parseability is reported as an independent
        // fact when the request names a delivery file; core completion and
        // controller acceptance remain the core's own gates and are never
        // inferred here.
        const delivery = await this.#deliveryFact(request);
        await this.mailbox.report(attempt, 'completed', { ...nativeMeta, ...completion, ...delivery, drained: true,
          pending_approval_ids: [], pending_approvals: [] });
        this.onEvent('attempt.observed', { attempt_id: attempt, native_session_id: nativeMeta.native_session_id,
          status: 'completed', requested_route: requested, effective_route: completion.effective_route,
          delivery_parseable: delivery.delivery_parseable ?? null });
        this.health.set('route', 'ok', { provider: completion.provider, model: completion.model, attempt });
        return;
      }
      if (failure) {
        const raw = [failure, failure.cause, failure.cause?.cause].filter(Boolean)
          .map(item => typeof item.message === 'string' ? `${item.name || 'Error'}: ${item.message}` : String(item))
          .join('\nCaused by: ');
        const info = classifyFailure(raw);
        const errorPath = path.join(this.mailbox.root, `${attempt}.error.log`);
        await fs.writeFile(errorPath, raw, { encoding: 'utf8', flag: 'wx' }).catch(() => {});
        const retryAt = info.retry_at ?? nowSec() + info.retry_after;
        const metadata = { ...nativeMeta, ...info, retry_at: retryAt,
          drained: disposed && handle ? true : !handle, error: raw.slice(0, 16384), error_path: errorPath,
          pending_approval_ids: [], pending_approvals: [] };
        if (['model_busy', 'rate_limited'].includes(info.failure_class) && disposed) {
          this.budget.remember({ provider: requested.provider, model: requested.model, retry_at: retryAt });
          this.health.set('route', 'degraded', { provider: requested.provider, model: requested.model,
            failure_class: info.failure_class, retry_at: retryAt });
        }
        await this.mailbox.report(attempt, controller.signal.aborted ? 'cancelled' : 'failed', metadata);
        this.onEvent('attempt.observed', { attempt_id: attempt, native_session_id: nativeMeta.native_session_id ?? null,
          status: controller.signal.aborted ? 'cancelled' : 'failed', failure_class: info.failure_class,
          classifier_revision: info.classifier_revision, drained: metadata.drained });
      }
    }
  }

  /**
   * Read-only delivery fact: does the file named by the request exist and does
   * it parse as JSON? Never a verdict — the core decides acceptance.
   */
  async #deliveryFact(request) {
    const path = request.delivery_path;
    if (typeof path !== 'string' || !path) return {};
    try {
      const text = await fs.readFile(path, 'utf8');
      JSON.parse(text);
      return { delivery_path: path, delivery_parseable: true };
    } catch (error) {
      return { delivery_path: path, delivery_parseable: false, delivery_error: error.code ?? 'unreadable' };
    }
  }

  /**
   * Heartbeat + claim + cancel + observation. Bounded by the shared budget;
   * a claim reserves a slot before awaiting so two projects cannot double-book.
   */
  async pump({ capabilities }) {
    if (this.stopped || this.pumping) return;
    this.pumping = true;
    try {
      const sessions = this.ctx.agents.list()
        .filter(agent => agent.session.header.cwd && path.resolve(agent.session.header.cwd) === this.project)
        .map(agent => ({ session_id: agent.id, cwd: agent.session.header.cwd,
          state: this.approvals.pendingOf(agent.id).ids.length ? 'awaiting_approval'
            : agent.status === 'running' ? 'working' : agent.status === 'idle' ? 'idle' : 'unknown',
          native_parent_session_id: agent.session.header.parentSession ?? null }));
      this.budget.prune();
      await this.mailbox.publishPresence({
        sessions, capabilities, projects: [...this.budget.projects],
        routeHealth: this.budget.health(),
        controlState: this.controlState ?? null,
      });
      const entries = await this.mailbox.entries();
      for (const [attempt, item] of this.active) {
        if (entries.includes(`${attempt}.cancel`)) item.controller.abort(Error('cancel requested'));
        if (item.observe && Date.now() - (item.observedAt ?? 0) >= 2000) {
          item.observedAt = Date.now();
          await item.observe();
        }
      }
      for (const file of entries.filter(name => /^[A-Za-z0-9._-]+\.request\.json$/.test(name))) {
        if (this.stopped || !this.budget.available) break;
        const attempt = file.slice(0, -'.request.json'.length);
        let request;
        try { request = await this.mailbox.claim(attempt); }
        catch (error) { this.logger.warn(`conductor-dsh claim ${attempt}: ${describeError(error)}`); continue; }
        const controller = new AbortController();
        const entry = { controller };
        this.active.set(attempt, entry);
        entry.promise = (async () => {
          try {
            if (await this.mailbox.hasCancel(attempt)) {
              await this.mailbox.report(attempt, 'cancelled', { drained: true, native_tool_calls: 0,
                native_tool_results: 0, pending_approval_ids: [], pending_approvals: [] });
              return;
            }
            await this.execute(request, controller);
          } catch (error) {
            await this.mailbox.report(attempt, 'unknown', { error: describeError(error), drained: false });
          } finally {
            this.active.delete(attempt);
            await this.mailbox.releaseSlot();
          }
        })();
      }
    } finally { this.pumping = false; }
  }

  /**
   * Crash reconciliation: re-read claimed attempts and native facts. There is
   * no verified native re-attach API in this Host, so an attempt whose handle
   * cannot be confirmed stays `unknown` with its placeholder kept; we never
   * delete the request to fake a fresh one and never re-dispatch.
   */
  async reconcile() {
    const found = [];
    // Route cooldowns survive activation, including standalone historical state
    // files whose original claimed request has already been retired.
    for (const file of (await this.mailbox.entries()).filter(name => name.endsWith('.state.json'))) {
      const state = await readJson(path.join(this.mailbox.root, file));
      if (!state?.error || state.status !== 'failed' || state.drained !== true) continue;
      const fact = classifyFailure(state.error);
      if (['rate_limited', 'model_busy'].includes(fact.failure_class)) {
        this.budget.remember({ provider: state.provider, model: state.model,
          retry_at: Math.max(state.retry_at ?? 0, fact.retry_at ?? 0) });
      }
    }
    for (const file of await this.mailbox.entries()) {
      if (!file.endsWith('.running.json')) continue;
      const attempt = file.slice(0, -'.running.json'.length);
      const request = await this.mailbox.readClaimed(attempt);
      const state = await this.mailbox.state(attempt);
      const nativeId = state?.native_session_id;
      const handle = nativeId ? this.ctx.agents.get(nativeId) : undefined;
      if (handle && request) {
        // The Session log proves the child exists: resume observation only.
        this.logger.warn(`conductor-dsh reconcile ${attempt}: observed a live native session ${nativeId}; resuming observation without a new dispatch`);
        found.push({ attempt, observed: true, native_session_id: nativeId });
        continue;
      }
      if (!['completed', 'failed', 'cancelled'].includes(state?.status) || state?.drained === false) {
        await this.mailbox.report(attempt, 'unknown', {
          ...(state ?? {}), attempt_id: attempt, drained: false, reconciled_by: this.identity.instanceId,
          reason: handle ? 'native_handle_visible' : 'no_confirmed_native_handle',
          error: state?.error ?? 'plugin restarted while the attempt was claimed; native drain is unconfirmed',
        });
        found.push({ attempt, observed: false, native_session_id: nativeId ?? null });
        this.onEvent('attempt.observed', { attempt_id: attempt, status: 'unknown', reason: 'reconciled_after_restart' });
      }
    }
    return found;
  }

  async stop() {
    this.stopped = true;
    while (this.pumping) await new Promise(resolve => setTimeout(resolve, 20));
    for (const entry of this.active.values()) entry.controller.abort(Error('DSH plugin stopping'));
    await Promise.allSettled([...this.active.values()].map(entry => entry.promise));
  }
}
