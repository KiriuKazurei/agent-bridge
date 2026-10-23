import { promises as fs } from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import Schema from '@deepseek-ai/schemastery';
import { SessionId } from '@deepseek-ai/dsh-session';
import { createUserMessage } from '@deepseek-ai/dsh-llm';

export const name = 'conductor-dsh';
export const inject = ['agents', 'agentPresets'];
export const Config = Schema.object({ project: Schema.string(), maxActive: Schema.number().default(4) });

export async function apply(ctx, config) {
  const project = await fs.realpath(config.project);
  const root = path.join(project, '.conductor', 'dsh');
  await fs.mkdir(root, { recursive: true });
  const owner = randomUUID();
  // A second profile must never consume this project's mailbox concurrently.
  const lockPath = path.join(root, 'owner.lock');
  const lock = await fs.open(lockPath, 'wx');
  await lock.writeFile(JSON.stringify({ pid: process.pid, owner }));
  let stopped = false, pumping = false;
  const active = new Map();
  const write = async (file, value) => {
    const temp = file + '.' + owner + '.new';
    await fs.writeFile(temp, JSON.stringify(value), 'utf8');
    await fs.rename(temp, file);
  };
  const stateWrites = new Map();
  const report = (attempt, status, extra = {}) => {
    const next = (stateWrites.get(attempt) || Promise.resolve()).catch(() => {}).then(() =>
      write(path.join(root, attempt + '.state.json'),
        { attempt_id: attempt, status, owner, updated_at: Date.now() / 1000, ...extra }));
    stateWrites.set(attempt, next);
    return next;
  };

  async function execute(request, controller) {
    const { attempt_id: attempt } = request;
    let handle, offError = () => {}, failure, completion;
    try {
      const cwd = await fs.realpath(request.cwd);
      const relative = path.relative(project, cwd);
      if (relative && !(relative.startsWith('.conductor' + path.sep + 'worktrees' + path.sep)))
        throw Error('cwd is not the project or an owned task worktree');
      const parent = ctx.agents.get(request.parent_session_id);
      if (!parent || await fs.realpath(parent.session.header.cwd) !== project)
        throw Error('the configured native parent session is unavailable or belongs to another project');
      if (!request.provider || !request.model) throw Error('exact provider and model are required');
      handle = await ctx.agents.create({
        sessionId: SessionId('session-' + randomUUID()), parentAgent: parent, signal: controller.signal,
        meta: { cwd, parentSession: parent.id, origin: 'subagent', agentPreset: 'standard' },
        setup: async agentCtx => { await ctx.get('agentPresets').mount(agentCtx, 'standard'); },
        agentOptions: { provider: request.provider, model: request.model }
      });
      const agent = handle.agent;
      offError = agent.ctx.on('agent/error', ({ error }) => { failure = error; });
      const cancel = () => agent.cancel({ kind: 'user' });
      controller.signal.addEventListener('abort', cancel, { once: true });
      const approvals = new Map();
      // Approvals are persisted Session events, not Cordis events of the same name.
      const offApproval = agent.ctx.on('session/event', (session, event) => {
        if (session !== agent.session) return;
        if (event.type === 'approval/asked') approvals.set(event.data.id, event.data);
        else if (event.type === 'approval/decided') approvals.delete(event.data.id);
        else return;
        void report(attempt, approvals.size ? 'blocked' : 'working', {
          native_session_id: agent.id, pending_approval_ids: [...approvals.keys()],
          pending_approvals: [...approvals.values()]
        });
      });
      try {
        controller.signal.throwIfAborted();
        await report(attempt, 'working', { native_session_id: agent.id });
        agent.followup(createUserMessage({ source: { kind: 'conductor', form: 'relay' }, content: [{ type: 'text', text:
          '主控已完成计划，并将在执行结束后独立验收。请执行本次任务，保留原生工具和审批，不重复派发规划/审查流程。\n\n' + request.prompt }] }));
        await agent.whenIdle();
        controller.signal.throwIfAborted();
        if (failure) throw failure;
        const events = agent.session.snapshotEvents();
        const end = events.filter(e => e.type === 'turn/end').at(-1);
        if (approvals.size || end?.data?.reason?.kind !== 'completed') throw Error('native turn did not complete');
        const header = events.filter(e => e.type === 'request/header').at(-1)?.data?.header?.config;
        if (header?.provider !== request.provider || header?.model !== request.model)
          throw Error('effective model/provider did not match the requested route');
        completion = { native_session_id: agent.id, provider: header.provider, model: header.model };
      } finally {
        offApproval();
        controller.signal.removeEventListener('abort', cancel);
      }
    } catch (error) {
      // Terminal state is published only after the native handle has drained below.
      failure = error;
    } finally {
      offError();
      try { await handle?.dispose(); }
      catch (error) { await report(attempt, 'unknown', { error: String(error) }); return; }
      if (!failure && completion) await report(attempt, 'completed', completion);
      if (failure) await report(attempt, controller.signal.aborted ? 'cancelled' : 'failed', { error: String(failure) });
    }
  }

  async function pump() {
    if (stopped || pumping) return;
    pumping = true;
    try {
      const sessions = ctx.agents.list().filter(a => a.session.header.cwd && path.resolve(a.session.header.cwd) === project)
        .map(a => ({ session_id: a.id, cwd: a.session.header.cwd }));
      await write(path.join(root, 'presence.json'), { version: 1, owner, updated_at: Date.now() / 1000, sessions,
        capabilities: ['native_sessions', 'session_approvals'] });
      const entries = await fs.readdir(root);
      for (const [attempt, entry] of active) {
        if (entries.includes(attempt + '.cancel')) entry.controller.abort(Error('cancel requested'));
      }
      for (const file of entries.filter(f => /^[A-Za-z0-9._-]+\.request\.json$/.test(f))) {
        if (stopped || active.size >= Math.max(1, Math.min(32, config.maxActive))) break;
        const attempt = file.slice(0, -'.request.json'.length);
        const source = path.join(root, file), claimed = path.join(root, attempt + '.running.json');
        await fs.rename(source, claimed);
        const controller = new AbortController();
        const promise = (async () => {
          try {
            const request = JSON.parse(await fs.readFile(claimed, 'utf8'));
            if (request.version !== 1 || request.attempt_id !== attempt) throw Error('mailbox identity mismatch');
            if (entries.includes(attempt + '.cancel')) { await report(attempt, 'cancelled'); return; }
            await execute(request, controller);
          } catch (error) { await report(attempt, 'failed', { error: String(error) }); }
        })().finally(() => active.delete(attempt));
        active.set(attempt, { controller, promise });
      }
    } finally { pumping = false; }
  }
  const timer = setInterval(() => { void pump().catch(e => ctx.logger.warn(String(e))); }, 500);
  timer.unref();
  ctx.effect(() => async () => {
    stopped = true; clearInterval(timer);
    while (pumping) await new Promise(resolve => setTimeout(resolve, 20));
    for (const entry of active.values()) entry.controller.abort(Error('DSH plugin stopping'));
    await Promise.allSettled([...active.values()].map(v => v.promise));
    await write(path.join(root, 'presence.json'), { owner, updated_at: 0, sessions: [] });
    await lock.close(); await fs.unlink(lockPath);
  });
  await pump();
}
