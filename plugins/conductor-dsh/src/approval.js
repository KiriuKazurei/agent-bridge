// Approval bridge. One native request has exactly one answerer: in bridge-only
// mode this plugin answers it and never falls back to the local UI in parallel;
// in native-ui mode it only observes. Correlation to the durable
// `approval/asked` id is by session + callId, and an ambiguous correlation is
// reported, never guessed.
import path from 'node:path';
import { nowSec, bridgeError, describeError, redact, APPROVAL_DROP_KEYS } from './util.js';
import { connectApprovalBridge } from '../approval-client.mjs';

const OUTCOMES = ['allowed-once', 'rejected', 'cancelled', 'unavailable'];

export class ApprovalBridge {
  constructor({ ctx, config, identity, health, logger, projectOf }) {
    this.ctx = ctx;
    this.config = config;
    this.identity = identity;
    this.health = health;
    this.logger = logger;
    this.projectOf = projectOf ?? (() => undefined);
    /** nativeSessionId -> { attempt, project } for sessions this plugin created. */
    this.tracked = new Map();
    /** nativeSessionId -> Map(askedId -> { callId, toolName, reason, asked_at, attempt }) */
    this.asked = new Map();
    /** askedId -> { item, project, nativeSessionId, outcome, acked } */
    this.inFlight = new Map();
    this.disposers = [];
  }

  get armed() { return this.config.approval.mode === 'bridge-only'; }

  track(nativeSessionId, { attempt, project }) {
    this.tracked.set(nativeSessionId, { attempt, project });
    if (!this.asked.has(nativeSessionId)) this.asked.set(nativeSessionId, new Map());
  }

  untrack(nativeSessionId) {
    this.tracked.delete(nativeSessionId);
    this.asked.delete(nativeSessionId);
  }

  /** What the executor publishes as pending_approval_ids / pending_approvals. */
  pendingOf(nativeSessionId) {
    const items = [...(this.asked.get(nativeSessionId)?.values() ?? [])];
    return { ids: items.map(item => item.id), items: items.map(item => redact({
      id: item.id, call_id: item.callId ?? null, tool_name: item.toolName ?? null,
      asked_at: item.asked_at, bridged: this.inFlight.has(item.id),
      status: this.inFlight.get(item.id)?.status ?? 'pending',
    }, { drop: APPROVAL_DROP_KEYS })) };
  }

  /**
   * Register observers and (in bridge mode) the answerer. The answerer is
   * prepended so it is the outermost listener: handling it here means the local
   * UI answerer is never reached for the same request.
   */
  apply() {
    const ctx = this.ctx;
    const offEvents = ctx.on('session/event', (session, event) => {
      if (event.type === 'approval/asked') {
        const bucket = this.asked.get(session.id) ?? new Map();
        bucket.set(event.data.id, { ...event.data, session_id: session.id, asked_at: event.time / 1000 });
        this.asked.set(session.id, bucket);
        this.health.set('approval', 'degraded', { stage: 'observed', native_session_id: session.id, asked_id: event.data.id });
      } else if (event.type === 'approval/decided') {
        const bucket = this.asked.get(session.id);
        const record = bucket?.get(event.data.id);
        if (bucket) bucket.delete(event.data.id);
        // Only after the matching decided event commits may we ack.
        const flight = this.inFlight.get(event.data.id);
        if (flight && record) {
          flight.native_outcome = OUTCOMES.includes(event.data.outcome) ? event.data.outcome : 'unavailable';
          flight.status = 'decided';
          void this.#acknowledge(flight).catch(error => {
            flight.error = describeError(error);
            this.logger.warn(`conductor-dsh approval ack ${event.data.id}: ${flight.error}`);
          });
        }
        this.health.set('approval', bucket?.size ? 'degraded' : 'ok', { stage: 'native_ack', native_session_id: session.id,
          asked_id: event.data.id, outcome: event.data.outcome });
      }
    });
    this.disposers.push(offEvents);

    if (!this.armed) {
      this.health.set('approval', 'ok', { mode: 'native-ui', answerer: 'observed-only',
        note: 'bridge answerer not armed; native approvals are handled in DSH' });
      return;
    }
    const self = this;
    const offAnswerer = ctx.on('approval/request', async function (req, next) {
      const agent = this?.agent ?? req?.agent;
      const session = agent?.session;
      // Only sessions this plugin created for a Conductor attempt are bridged;
      // every other session keeps the native DSH behaviour.
      if (!session || !self.tracked.has(session.id)) return next();
      return await self.#answer(session, req, next);
    }, { prepend: true });
    this.disposers.push(offAnswerer);
    this.health.set('approval', 'ok', { mode: 'bridge-only', answerer: 'armed',
      native_observer: true, bridge_transport: 'pending-discovery' });
  }

  /**
   * Correlate the request to a durable asked event, submit to Conductor, and
   * return the decision to the native answerer. Failures are fail-closed.
   */
  async #answer(session, req, next) {
    const signal = req.signal;
    const bucket = this.asked.get(session.id) ?? new Map();
    const candidates = [...bucket.values()].filter(item =>
      (req.callId === undefined ? true : item.callId === req.callId) && item.toolName === req.toolName);
    const matched = candidates.length === 1 ? candidates[0] : undefined;
    if (!matched) {
      // Ambiguous or missing correlation: never guess a native approval id.
      this.health.set('approval', 'blocked', { stage: 'correlation', native_session_id: session.id,
        call_id: req.callId ?? null, candidates: candidates.length,
        reason: candidates.length === 0 ? 'no_matching_asked_event' : 'ambiguous_asked_events' });
      return 'unavailable';
    }
    const project = this.tracked.get(session.id)?.project;
    if (!project) return 'unavailable';
    if (signal?.aborted) return 'cancelled';

    let client;
    try { client = await connectApprovalBridge(project); }
    catch (error) {
      this.health.set('approval', 'blocked', { stage: 'bridge_transport', reason: describeError(error),
        mode: 'bridge-only', fallback: 'none' });
      // The bridge never obtained and never released handling: no local fallback.
      return 'unavailable';
    }

    const binding = this.#bindingOf(matched, req, session, project);
    const maxWait = Math.max(30, this.config.approval.maxWaitSeconds);
    const deadline = nowSec() + maxWait;
    let item;
    try {
      item = await this.#submitWithBindingWait(client, binding, signal, deadline);
    } catch (error) {
      this.health.set('approval', 'blocked', { stage: 'submit', reason: describeError(error), asked_id: matched.id });
      return 'unavailable';
    }
    const flight = { id: matched.id, item, project, nativeSessionId: session.id, status: 'waiting', binding: item.fingerprint };
    this.inFlight.set(matched.id, flight);
    this.health.set('approval', 'degraded', { stage: 'submitted', asked_id: matched.id, approval_id: item.approval_id,
      resolution: 'pending_human_decision' });
    try {
      if (signal) signal.addEventListener('abort', () => { flight.status = 'cancelled'; }, { once: true });
      const outcome = await client.wait(item, signal);
      if (flight.status === 'cancelled' || signal?.aborted) return 'cancelled';
      if (!OUTCOMES.includes(outcome)) return 'unavailable';
      flight.status = 'returned';
      flight.outcome = outcome;
      this.health.set('approval', outcome === 'allowed-once' ? 'ok' : 'degraded', {
        stage: 'decision', asked_id: matched.id, approval_id: item.approval_id, outcome });
      // Returning 'allowed-once' grants only this one action; the native service
      // still writes approval/decided and we ack only after that commit.
      return outcome;
    } catch (error) {
      flight.status = 'failed';
      flight.error = describeError(error);
      this.health.set('approval', 'blocked', { stage: 'wait', reason: flight.error, asked_id: matched.id });
      return 'unavailable';
    } finally {
      // A late human decision after cancellation is never replayed to the tool.
      setTimeout(() => { if (this.inFlight.get(matched.id) === flight) this.inFlight.delete(matched.id); }, 60_000).unref?.();
    }
  }

  /**
   * Build the v1 submit body. `action.command` must carry the COMPLETE
   * invocation for the human decision (spec section 3.4.4), so it is recovered
   * from the child session's durable `tool/call` event by callId — the answerer
   * payload itself does not include arguments. When no such event exists the
   * command says so explicitly instead of presenting a bare tool name as if it
   * were the command. The v1 field set is closed: no extra keys are added.
   */
  #bindingOf(asked, req, session, project) {
    const attempt = this.tracked.get(session.id)?.attempt ?? null;
    const expires = Math.min(nowSec() + this.config.approval.maxWaitSeconds, nowSec() + 900);
    const toolName = req.toolName ?? asked.toolName ?? 'unknown-tool';
    const callId = req.callId ?? asked.callId ?? null;
    return {
      version: 1,
      approval_id: `bridge-${session.id.slice(-12)}-${asked.id.slice(0, 8)}`,
      task_id: attempt ? attempt.replace(/-a\d+$/, '') : null,
      attempt_id: attempt,
      native_session_id: session.id,
      native_approval_id: asked.id,
      tool_name: toolName,
      call_id: callId,
      reason: typeof req.reason === 'string' && req.reason.trim() ? req.reason.trim().slice(0, 4000) : 'native approval requested',
      action: {
        command: this.#describeAction(session, toolName, callId),
        cwd: session.header?.cwd ?? project,
        sandbox_permissions: 'require_escalated',
      },
      expires_at: Math.floor(expires),
    };
  }

  /** Serialize the real pending invocation from the session log, if recorded. */
  #describeAction(session, toolName, callId) {
    try {
      const events = session.snapshotEvents?.() ?? [];
      const call = [...events].reverse().find(event =>
        event.type === 'tool/call' && event.data?.callId === callId);
      if (!call) return `${toolName} (arguments unavailable in the native v1 payload)`;
      let args = call.data.arguments;
      try { if (typeof args === 'string') args = JSON.parse(args); } catch { /* keep raw */ }
      return `${call.data.name ?? toolName} ${JSON.stringify(args ?? {})}`.slice(0, 8000);
    } catch (error) {
      return `${toolName} (arguments unreadable: ${String(error?.message ?? error)})`;
    }
  }

  /**
   * `409 approval_binding` means the binding is not visible yet: wait for the
   * same request. Never switch attempt or approval id, never resubmit a new id.
   */
  async #submitWithBindingWait(client, binding, signal, deadline) {
    let delayMs = 250;
    for (;;) {
      if (signal?.aborted) throw bridgeError('approval_binding', 'the native request was cancelled', { status: 409 });
      try { return await client.submit(binding, signal); }
      catch (error) {
        if (!String(describeError(error)).includes('approval_binding')) throw error;
        if (nowSec() >= deadline) throw bridgeError('approval_binding', 'approval binding never became visible',
          { status: 409, retryable: true, details: { approval_id: binding.approval_id } });
        await new Promise(resolve => setTimeout(resolve, delayMs).unref?.());
        delayMs = Math.min(2000, delayMs * 2);
      }
    }
  }

  async #acknowledge(flight) {
    const client = await connectApprovalBridge(flight.project);
    await client.acknowledge(flight.item, flight.native_outcome);
    flight.acked = true;
    this.health.set('approval', 'ok', { stage: 'acked', approval_id: flight.item.approval_id,
      outcome: flight.native_outcome, native_decided: true });
  }

  status() {
    const pending = [...this.asked.values()].reduce((total, bucket) => total + bucket.size, 0);
    return {
      mode: this.config.approval.mode,
      armed: this.armed,
      tracked_sessions: this.tracked.size,
      pending,
      in_flight: [...this.inFlight.values()].map(flight => ({
        approval_id: flight.item?.approval_id ?? null, asked_id: flight.id, status: flight.status,
        outcome: flight.outcome ?? null, native_outcome: flight.native_outcome ?? null, acked: flight.acked === true,
      })),
      native_observer: true,
      answerer: this.armed ? 'bridge' : 'native-ui',
    };
  }

  dispose() {
    for (const dispose of this.disposers) { try { dispose(); } catch {} }
    this.disposers = [];
    this.tracked.clear();
    this.asked.clear();
  }
}
