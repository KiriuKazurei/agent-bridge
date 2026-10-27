// Native session creation/resume only. No prompt is dispatched by this module.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { atomicWrite } from './util.js';

const validId = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(value);

/** Synthetic closed DSH V4 turns; foreign tools are labelled historical text. */
export function buildImportSeed(messages, now = Date.now(), source = null) {
  if (!Array.isArray(messages) || !messages.length) throw Error('no importable messages');
  const events = [];
  const add = (type, data, surface = false) => events.push({ type, seq: events.length, time: now,
    data, ...(surface ? { surfaceOp: 'append' } : {}) });
  let turn = 0;
  for (const item of messages) {
    if (!item || typeof item.text !== 'string' || !['user', 'assistant', 'reference', 'tool_call', 'tool_result'].includes(item.role)) {
      throw Error('unsupported import message');
    }
    turn++;
    add('turn/start', { turn }); add('step/start', { turn, step: 1 });
    const text = item.role === 'user' || item.role === 'assistant' ? item.text
      : `[Codex 历史参考 · ${item.role}${item.name ? ' · ' + item.name : ''}${item.call_id ? ' · ' + item.call_id : ''}]\n${item.text}`;
    const content = [{ type: 'text', text }];
    const id = `conductor-import-${turn}`;
    if (item.role === 'user' || item.role === 'reference') {
      add('user/message', { id, role: 'user', content,
        source: item.role === 'user' ? { kind: 'user' } : { kind: 'conductor-import', form: 'recall' } }, true);
    } else {
      add('assistant/message', { turn, step: 1,
        message: { id, role: 'assistant', content, source: { kind: 'model', provider: 'conductor-import', model: 'codex-history' } },
        stream: [{ type: 'text-chunks', time0: now, index: 0, dt: [], texts: [text] },
          { type: 'chunk', time: now, chunk: { type: 'finish', reason: { kind: 'stop' } } }] }, true);
    }
    add('step/end', { turn, step: 1 }); add('turn/end', { turn, reason: { kind: 'completed' } });
  }
  if (source) events.push({ type: 'plugin:conductor-dsh/import', seq: events.length, time: now, ignorable: true,
    data: { source_sha256: source.sha256, source_session_id: source.session_id } });
  return events;
}

export class NativeSessionOperations {
  constructor({ ctx, binding }) {
    this.ctx = ctx; this.binding = binding; this.root = path.join(binding.mailbox, 'session-operations');
    this.busy = false; this.handles = new Map();
  }

  async pump() {
    if (this.stopped || this.busy || this.binding.role !== 'consumer') return;
    this.busy = true;
    try {
      await fs.mkdir(this.root, { recursive: true });
      const files = await fs.readdir(this.root);
      let processed = 0;
      for (const file of files.filter(name => /\.(request|running)\.json$/.test(name))) {
        if (this.stopped) break;
        const id = file.replace(/\.(request|running)\.json$/, '');
        if (!validId(id)) continue;
        const resultPath = path.join(this.root, id + '.result.json');
        if (await fs.stat(resultPath).then(() => true, () => false)) continue;
        if (processed++ >= 20) break;
        const recovering = file.endsWith('.running.json');
        const running = path.join(this.root, id + '.running.json');
        if (!recovering) await fs.rename(path.join(this.root, file), running);
        let request;
        this.stage = 'validate';
        try {
          if ((await fs.stat(running)).size > 16 * 1024 * 1024) throw Error('session operation too large');
          request = JSON.parse(await fs.readFile(running, 'utf8'));
          if (request.version !== 1 || request.request_id !== id || !['bridge', 'import_codex'].includes(request.operation)
              || typeof request.native_session_id !== 'string' || !/^session-[A-Za-z0-9-]+$/.test(request.native_session_id)
              || await fs.realpath(request.cwd) !== await fs.realpath(this.binding.root)) throw Error('session operation identity mismatch');
          const receipt = await this.execute(request, recovering);
          await atomicWrite(resultPath, { request_id: id, operation: request.operation, native_session_id: request.native_session_id,
            status: 'completed', automatic_execution: false, ...receipt }, 'native-sessions');
        } catch (error) {
          await atomicWrite(resultPath, { request_id: id, operation: request?.operation, native_session_id: request?.native_session_id,
            status: recovering || this.ctx.agents.get(request?.native_session_id) ? 'unknown' : 'failed', automatic_execution: false,
            error: { code: error.code ?? 'native_session_failed', message: error.message ?? String(error),
              stage: this.stage, native_name: error.name ?? null } }, 'native-sessions');
        }
      }
    } finally { this.busy = false; }
  }

  async execute(request, recovering) {
    const id = request.native_session_id;
    const persistence = this.ctx.get('sessionPersistence');
    if (!persistence?.open) throw Error('native persistence reader unavailable');
    let agent = this.ctx.agents.get(id);
    const setup = async agentCtx => { await this.ctx.get('agentPresets').mount(agentCtx, 'standard'); };
    const route = request.operation === 'bridge' ? { provider: request.provider, model: request.model } : {};
    if (!agent) {
      let handle;
      let stored = false;
      if (request.operation === 'import_codex' && persistence.stat) {
        this.stage = 'stat';
        try { stored = (await persistence.stat(id)) !== undefined; }
        catch (error) { if (error.name !== 'SessionPersistenceNotFoundError') throw error; }
      }
      if (request.operation === 'bridge' || recovering || stored) {
        this.stage = 'resume';
        // An interrupted create is never replayed. Resume the deterministic id;
        // an ambiguous/missing result is reported unknown for inspection.
        handle = await this.ctx.agents.resume({ resumeSessionId: id, setup, agentOptions: route });
      } else {
        this.stage = 'create';
        handle = await this.ctx.agents.create({ sessionId: id, setup, meta: { cwd: request.cwd, agentPreset: 'standard' },
          seed: buildImportSeed(request.messages, Date.now(), request.source), agentOptions: route });
      }
      this.handles.set(id, handle); agent = handle.agent;
    }
    if (await fs.realpath(agent.session.header.cwd) !== await fs.realpath(request.cwd)) throw Error('native session cwd mismatch');
    this.stage = 'flush';
    const sessions = this.ctx.get('sessions');
    if (!sessions?.flush || !(await sessions.flush(agent.session))) throw Error('native persistence flush unavailable');
    this.stage = 'readback_open';
    const reader = await persistence.open(id, 'read');
    let stored;
    this.stage = 'readback_read';
    try { stored = await reader.read(); } finally { await reader.close(); }
    this.stage = 'verify';
    const events = stored.events;
    if (!Array.isArray(events)) throw Error('native persistence returned no event log');
    const live = agent.session.snapshotEvents();
    // Compare durable contents with the native projection before reporting success.
    const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
    if (digest(events) !== digest(live)) throw Error('native durable readback differs from the imported session');
    if (request.operation === 'import_codex') {
      const expected = request.messages.length;
      const provenance = events.findIndex(event => event.type === 'plugin:conductor-dsh/import' && event.data.source_sha256 === request.source?.sha256);
      if (request.source && provenance < 0) throw Error('native import provenance mismatch');
      const imported = (provenance < 0 ? events : events.slice(0, provenance)).filter(event => ['user/message', 'assistant/message'].includes(event.type));
      if (imported.length !== expected) throw Error('native import message count mismatch');
    } else {
      if (agent.session.header.origin === 'subagent' || agent.session.header.delegationDepth > 0) throw Error('cannot bridge a subagent session');
      this.binding.bound.dsh_parent_session = id;
    }
    return { native_verified: true, native_readback: true, message_count: request.messages?.length ?? null,
      source_sha256: request.source?.sha256 ?? null,
      note: request.operation === 'bridge' ? '原生会话已恢复；未发送模型请求' : '历史消息已导入；工具作为历史参考，隐藏推理与附件未迁移' };
  }

  async dispose() {
    this.stopped = true;
    while (this.busy) await new Promise(resolve => setTimeout(resolve, 20));
    for (const handle of this.handles.values()) await handle.dispose();
    this.handles.clear();
  }
}
