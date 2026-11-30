// Actual plugin lifecycle against an in-memory native Host; no DSH/model process.
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { promises as fs } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';

registerHooks({ resolve(specifier, context, next) {
  const sources = {
    '@deepseek-ai/schemastery': 'const s=()=>({default(){return this}});export default {object:v=>v,string:s,number:s,boolean:s,union:s,array:s,dict:s};',
    '@deepseek-ai/dsh-session': 'export const SessionId=x=>x;',
    '@deepseek-ai/dsh-scope': 'export const createScope=ctx=>({ctx,dispose:async()=>{}});export const scopeOf=()=>undefined;',
    '@deepseek-ai/dsh-mcp-client': 'export const name="mcp-client",inject=[],Config={};export const apply=()=>{};',
    '@deepseek-ai/dsh-llm': 'export const createUserMessage=x=>x;'
  };
  return specifier in sources ? { url: 'data:text/javascript,' + encodeURIComponent(sources[specifier]), shortCircuit: true } : next(specifier, context);
} });
const { apply: applyPlugin, classifyFailure, nativeProgress } = await import('../plugins/conductor-dsh/src/index.js');
const { connectApprovalBridge } = await import('../plugins/conductor-dsh/approval-client.mjs');
const { validateOperation } = await import('../plugins/conductor-dsh/src/operations.js');

test('model-facing tools register raw object schemas instead of authoring shorthand', async () => {
  const { registerTools } = await import('../plugins/conductor-dsh/src/tools.js');
  const definitions = [];
  registerTools({ ctx: { tools: { register: tool => { definitions.push(tool); return () => {}; } } }, service: {}, logger: {} });
  for (const tool of definitions) {
    assert.equal(tool.parameters.type, 'object', tool.name);
    for (const property of Object.values(tool.parameters.properties)) assert.notEqual(property.required, true);
  }
  const operation = definitions.find(tool => tool.name === 'conductor_dsh_bridge_operation');
  assert.deepEqual(operation.parameters.required, ['request_id', 'type']);
});

test('session snapshots correlate only their own dispatched attempt including task worktrees', async () => {
  const { Executor } = await import('../plugins/conductor-dsh/src/executor.js');
  const root = path.resolve('fixture-project');
  const agents = [
    { id: 'manual', status: 'idle', session: { header: { cwd: root } } },
    { id: 'worker', status: 'running', session: { header: { cwd: path.join(root, '.conductor/worktrees/a'), parentSession: 'parent' } } },
    { id: 'foreign', status: 'running', session: { header: { cwd: path.resolve('elsewhere') } } },
  ];
  const executor = new Executor({ ctx: { agents: { list: () => agents } }, binding: { root },
    approvals: { pendingOf: () => ({ ids: [] }) } });
  executor.active.set('task-a1', { agent: agents[1], provenance: { task_id: 'task', host: 'codex', session_id: 'codex-parent' } });
  const sessions = executor.sessionsSnapshot();
  assert.equal(sessions.length, 2);
  assert.deepEqual(sessions[0].active_attempt_ids, []);
  assert.deepEqual(sessions[1].active_attempt_ids, ['task-a1']);
  assert.equal(sessions[1].dispatch_source.host, 'codex');
  assert.equal(sessions[1].dispatch_source.task_id, 'task');
  assert.equal(sessions[1].state, 'working');
  agents[1].status = 'idle';
  assert.equal(executor.sessionsSnapshot()[1].state, 'idle');
});

// Shared reduced native Host. Management services added in v0.3 are local mocks;
// execution fixtures below still own the actual agent handles and event logs.
async function apply(ctx, config) {
  const originalGet = ctx.get?.bind(ctx);
  const originalLlm = originalGet?.('llm');
  const llm = { listProviders: () => [{ id: 'p' }], listModels: () => [], resolveModelInfo: () => ({}), ...originalLlm };
  const presets = originalGet?.('agentPresets') ?? { mount: async () => {} };
  ctx.get = name => name === 'llm' ? llm : name === 'agentPresets' ? presets : undefined;
  ctx.tools ??= { register: () => () => {}, schemas: () => [] };
  ctx.commands ??= { register: () => () => {} };
  const listeners = new Map();
  ctx.on ??= (name, fn) => { const list = listeners.get(name) ?? []; list.push(fn); listeners.set(name, list); return () => { list.splice(list.indexOf(fn), 1); }; };
  const createAgent = ctx.agents.create.bind(ctx.agents);
  ctx.agents.create = async options => {
    const handle = await createAgent(options);
    handle.agent.session.id ??= handle.agent.id;
    const on = handle.agent.ctx?.on.bind(handle.agent.ctx);
    if (on) handle.agent.ctx.on = (name, fn) => on(name, (...args) => { for (const listener of listeners.get(name) ?? []) listener(...args); return fn(...args); });
    return handle;
  };
  ctx.inject ??= () => {};
  const projects = new Set([config.project, ...(config.projects ?? []), ...ctx.agents.list().map(agent => agent.session.header.cwd)].filter(Boolean));
  for (const project of projects) {
    const file = path.join(project, '.conductor/config.toml');
    await fs.mkdir(path.dirname(file), { recursive: true });
    await fs.writeFile(file, 'default_executor = "dsh:desktop"\n', { flag: 'wx' }).catch(error => { if (error.code !== 'EEXIST') throw error; });
  }
  return applyPlugin(ctx, config);
}

test('operation contract treats an omitted or null expected_revision as one no-CAS request', () => {
  const base = { type: 'mcp.status', target: { host: 'dsh' }, parameters: {} };
  const omitted = validateOperation({ ...base });
  const explicitNull = validateOperation({ ...base, expected_revision: null });
  // The control plane's command JSON carried `expected_revision: null` when the
  // caller observed no revision; a real installed plugin once answered that
  // command with invalid_args. Null and omission are the same protocol fact.
  assert.equal(omitted.expected_revision, null);
  assert.deepEqual(explicitNull, omitted);
  assert.equal(validateOperation({ ...base, expected_revision: 'rev-7' }).expected_revision, 'rev-7');
  assert.throws(() => validateOperation({ ...base, expected_revision: 7 }),
    error => error.code === 'invalid_args');
});

test('native session import preserves roles and makes tools historical without dispatch', async () => {
  const { buildImportSeed, NativeSessionOperations } = await import('../plugins/conductor-dsh/src/native-sessions.js');
  const messages = [{ id: 'u', role: 'user', text: '问题' }, { id: 'a', role: 'assistant', text: '回答' },
    { id: 'c', role: 'tool_call', name: 'exec_command', call_id: 'x', text: 'dangerous command' }];
  const seed = buildImportSeed(messages);
  assert.deepEqual(seed.filter(x => x.type === 'user/message').map(x => x.data.role), ['user']);
  assert.equal(seed.filter(x => x.type === 'assistant/message').length, 2);
  assert.equal(seed.filter(x => x.type === 'tool/call').length, 0);
  assert.ok(JSON.stringify(seed).includes('dangerous command'));
  assert.deepEqual(seed.map(x => x.seq), seed.map((_, i) => i));
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-session-import-'));
  const root = path.join(project, '.conductor/dsh/session-operations'); await fs.mkdir(root, { recursive: true });
  const calls = [], agents = new Map();
  let durable = null;
  const sessionsService = { flush: async session => { durable = session.snapshotEvents(); return true; } };
  const ctx = { get: key => key === 'sessions' ? sessionsService : key === 'sessionPersistence' ? { stat: async () => durable ? {} : undefined,
    open: async () => ({ read: async () => ({ events: durable }), close: async () => {} }) } : ({ mount: async () => {} }), agents: {
    get: id => agents.get(id), resume: async () => { throw Error('not found'); },
    create: async options => {
      calls.push(options); const agent = { id: options.sessionId, session: { header: { cwd: project }, snapshotEvents: () => options.seed },
        dispatch: () => assert.fail('import must not send a prompt') };
      agents.set(agent.id, agent); return { agent, dispose: async () => {} };
    } } };
  Object.defineProperty(ctx, 'sessions', { get() { throw Error('cannot get property "sessions" without inject'); } });
  const service = new NativeSessionOperations({ ctx, binding: { root: project, mailbox: path.dirname(root), role: 'consumer', bound: {} } });
  const request = { version: 1, request_id: 'import-test', cwd: project, operation: 'import_codex', native_session_id: 'session-import-test', source: {sha256:'snapshot',session_id:'codex'}, messages };
  await fs.writeFile(path.join(root, 'import-test.request.json'), JSON.stringify(request));
  await service.pump(); await service.pump();
  const receipt = JSON.parse(await fs.readFile(path.join(root, 'import-test.result.json'), 'utf8'));
  assert.equal(receipt.status, 'completed'); assert.equal(receipt.native_verified, true);
  assert.equal(calls.length, 1); assert.ok(durable.length > 0);
  assert.equal(receipt.automatic_execution, false);
  assert.equal(receipt.native_session_id, 'session-import-test');
  await fs.writeFile(path.join(root, 'repeat-test.request.json'), JSON.stringify({...request, request_id:'repeat-test'}));
  await service.pump();
  assert.equal(JSON.parse(await fs.readFile(path.join(root, 'repeat-test.result.json'), 'utf8')).status, 'completed');
  assert.equal(calls.length, 1);
});

test('installed DSH validates, persists and restores imported history', { skip: !process.env.CONDUCTOR_DSH_NATIVE_MODULES }, async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-native-store-'));
  // A separate process uses the real packaged dependencies, without mock hooks.
  const code = `
    import assert from 'node:assert/strict';
    const modules = process.env.CONDUCTOR_DSH_NATIVE_MODULES;
    const { pathToFileURL } = await import('node:url');
    const load = name => import(pathToFileURL(modules + '/@deepseek-ai/' + name + '/lib/index.js').href);
    const { Session, SESSION_FORMAT_VERSION } = await load('dsh-session');
    const { Context } = await load('cordis');
    const persistencePlugin = await load('dsh-session-persistence-jsonl');
    const { buildImportSeed } = await import(${JSON.stringify(new URL('../plugins/conductor-dsh/src/native-sessions.js', import.meta.url).href)});
    const messages = [{id:'u',role:'user',text:'原生问题'}, {id:'a',role:'assistant',text:'原生回答'}, {id:'tool',role:'tool_result',text:'历史结果'}];
    const session = Session.create('session-native-contract', buildImportSeed(messages, Date.now(), {sha256:'native-source',session_id:'source'}), {id:'session-native-contract', version:SESSION_FORMAT_VERSION, createdAt:Date.now(), isSeeded:false, cwd: ${JSON.stringify(root)}});
    assert.equal(session.header.version, SESSION_FORMAT_VERSION);
    const ctx = new Context();
    const fiber = ctx.plugin(persistencePlugin, {root: ${JSON.stringify(root)}, compression:'none'});
    await fiber;
    const store = ctx.get('sessionPersistence');
    try {
      const writer = await store.create(session.header);
      await writer.append(session.snapshotEvents()); await writer.flush(); await writer.close();
      const reader = await store.open(session.id, 'read');
      const {events} = await reader.read(); const header = reader.header; await reader.close();
      const restored = Session.create(session.id, events, header);
      assert.deepEqual(restored.snapshotEvents(), session.snapshotEvents());
      assert.equal(events.filter(e=>e.type==='assistant/message').length,2);
      assert.ok(!events.some(e=>e.type==='tool/call'));
      console.log(JSON.stringify({native_version:SESSION_FORMAT_VERSION, events:events.length, durable_readback:true}));
    } finally { await fiber.dispose(); }
  `;
  const result = spawnSync(process.execPath, ['--input-type=module', '-e', code], { encoding: 'utf8', windowsHide: true, timeout: 20000 });
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.ok(result.stdout.includes('"durable_readback":true'));
});

test('Python and native plugin use the shared failure classification corpus', async () => {
  const cases = JSON.parse(await fs.readFile(new URL('./fixtures/failure-cases.json', import.meta.url), 'utf8'));
  for (const item of cases) {
    const result = classifyFailure(item.message, item.now);
    assert.equal(result.failure_class, item.expected, item.message);
    assert.equal(result.classifier_revision, '2026-10-27.1');
    for (const key of ['retry_at', 'retry_after']) if (key in item) assert.equal(result[key], item[key]);
  }
});

test('native progress pairs real tool events and never copies commands or results', () => {
  const events = [
    { type: 'tool/call', time: 100000, data: { callId: 'a', name: 'pwsh', arguments: JSON.stringify({ command: 'secret-command', timeoutMs: 60000 }) } },
    { type: 'tool/call', time: 110000, data: { callId: 'b', name: 'read', arguments: {} } },
    { type: 'tool/result', time: 120000, data: { message: { toolCallId: 'b', content: 'secret-result' } } }
  ];
  const progress = nativeProgress(events, 171);
  assert.equal(progress.native_tool_calls, 2);
  assert.equal(progress.native_tool_results, 1);
  assert.deepEqual(progress.native_progress, { last_event_at: 120, pending_tools: 1,
    current_tool: { tool_name: 'pwsh', started_at: 100, timeout_seconds: 60, elapsed_seconds: 71, overdue: true } });
  assert.ok(!JSON.stringify(progress).includes('secret'));
  events.push({ type: 'tool/result', time: 172000, data: { message: { toolCallId: 'a', content: 'secret-result' } } });
  assert.equal(nativeProgress(events, 173).native_progress.current_tool, null);
  assert.equal(nativeProgress(events, 173).native_tool_results, 2);
});

test('control outbox stays bounded, contiguous and durable across a restart', async () => {
  const { Outbox } = await import('../plugins/conductor-dsh/src/control.js');
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-outbox-'));
  const file = path.join(folder, 'control-outbox.json');
  const warnings = [];
  const instanceId = 'instance-outbox-bounded';
  const outbox = new Outbox({ file, instanceId, logger: { warn: message => warnings.push(String(message)) } });
  for (let index = 0; index < 620; index++) {
    await outbox.append({ type: index % 40 === 0 ? 'attempt.observed' : 'plugin.heartbeat', payload: { index } });
  }
  const pending = outbox.pending();
  assert.ok(pending.length <= 500, `the outbox must stay bounded, got ${pending.length}`);
  assert.deepEqual(pending.map(item => item.seq), pending.map((_, i) => i + 1),
    'a hole in the sequence would be rejected by the server forever');
  assert.equal(pending.at(-1).data.index, 619, 'the newest observation survives');
  assert.ok(pending.every(item => item.type === 'attempt.observed' || item.type === 'plugin.heartbeat'));
  assert.ok(pending.some(item => item.type === 'attempt.observed' && item.data.index === 0),
    'a receipt-bearing event is never coalesced away');
  assert.ok(outbox.gaps > 0 && warnings.length > 0, 'the dropped observations are reported, not hidden');
  assert.ok(pending.every(item => item.sent === false), 'nothing was on the wire, so every surviving event is unsent');
  const stored = JSON.parse(await fs.readFile(file, 'utf8'));
  assert.equal(stored.plugin_instance_id, instanceId);
  assert.equal(stored.acked_seq, 0);
  const reloaded = new Outbox({ file, instanceId, logger: { warn: () => {} } });
  await reloaded.load();
  assert.equal(reloaded.nextSeq, outbox.nextSeq);
  assert.deepEqual(reloaded.entries.map(item => item.seq), pending.map(item => item.seq));

  // A server that already holds a lower sequence must not force a rewrite of
  // events above it; the acknowledged prefix is dropped and the rest keeps seq.
  const small = new Outbox({ file: path.join(folder, 'small-outbox.json'), instanceId: 'instance-small',
    logger: { warn: () => {} } });
  for (const type of ['attempt.observed', 'plugin.heartbeat', 'sessions.changed']) await small.append({ type, payload: {} });
  assert.deepEqual(await small.noteGap(2), { dropped: 1, renumbered: 0, blocked: false });
  assert.deepEqual(small.pending().map(item => item.seq), [2, 3]);
  assert.equal(small.ackedSeq, 1);
  await small.append({ type: 'plugin.heartbeat', payload: { after: true } });
  assert.deepEqual(small.pending().map(item => item.seq), [2, 3, 4]);
});

test('control outbox serializes concurrent append/ack/flush and recovers from a failed write', async () => {
  const { Outbox, ControlClient } = await import('../plugins/conductor-dsh/src/control.js');
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-outbox-concurrent-'));
  const file = path.join(folder, 'control-outbox.json');
  const instanceId = 'instance-concurrent';
  const outbox = new Outbox({ file, instanceId, logger: { warn: () => {}, info: () => {} } });
  const appended = await Promise.all(Array.from({ length: 30 }, (_, index) =>
    outbox.append({ type: 'attempt.observed', payload: { index } })));
  assert.equal(appended.length, 30);
  assert.equal(new Set(appended.map(item => item.event_id)).size, 30);
  assert.deepEqual(outbox.pending().map(item => item.seq), Array.from({ length: 30 }, (_, index) => index + 1));

  const reloaded = new Outbox({ file, instanceId, logger: { warn: () => {} } });
  await reloaded.load();
  assert.equal(reloaded.pending().length, 30);
  assert.equal(reloaded.nextSeq, 31);
  await reloaded.markSent(reloaded.pending().slice(0, 10).map(item => item.event_id));
  assert.ok(reloaded.pending().slice(0, 10).every(item => item.sent === true));
  await reloaded.acknowledge(10);
  assert.deepEqual(reloaded.pending().map(item => item.seq), Array.from({ length: 20 }, (_, index) => index + 11));
  const [acked, event] = await Promise.all([reloaded.acknowledge(15),
    reloaded.append({ type: 'plugin.heartbeat', payload: { after: true } })]);
  assert.equal(acked, true);
  assert.equal(event.seq, 31);
  const after = new Outbox({ file, instanceId, logger: { warn: () => {} } });
  await after.load();
  assert.equal(after.ackedSeq, 15);
  assert.equal(after.pending().length, 16);
  assert.equal(after.pending().at(-1).seq, 31);

  // A failed write rolls the in-memory mutation back; once the path is usable
  // the same outbox continues from the same sequence.
  const blocker = path.join(folder, 'not-a-directory');
  await fs.writeFile(blocker, 'file');
  const failing = new Outbox({ file: path.join(blocker, 'control-outbox.json'), instanceId: 'instance-failing',
    logger: { warn: () => {}, info: () => {} } });
  await assert.rejects(failing.append({ type: 'attempt.observed', payload: {} }), /EEXIST|ENOTDIR|EPERM|EACCES/);
  assert.equal(failing.pending().length, 0);
  assert.equal(failing.nextSeq, 1);
  await fs.rm(blocker);
  await fs.mkdir(blocker);
  const recovered = await failing.append({ type: 'attempt.observed', payload: { recovered: true } });
  assert.equal(recovered.seq, 1);
  assert.equal(failing.pending().length, 1);

  // Concurrent flushes must not send the same sequence twice; appends that
  // arrive while the first flush is in flight are picked up by the next round.
  const clientFolder = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-outbox-flush-'));
  const client = new ControlClient({ ctx: {}, config: {}, project: clientFolder,
    identity: { instanceId: 'instance-flush', profileId: 'profile-flush', registerPayload: extra => extra },
    health: { set: () => {}, get: () => ({}) }, logger: { warn: () => {}, info: () => {}, debug: () => {} } });
  client.descriptor = { version: 1, api_version: 'bridge-control/1', base_url: 'http://127.0.0.1:9',
    project_id: 'project-flush', plugin_token: 'token', instance_id: 'server-flush',
    expires_at: Date.now() / 1000 + 60 };
  client.connection = { connection_id: 'connection-flush', heartbeat_seconds: 2, stale_after_seconds: 10 };
  const sent = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    if (!String(url).endsWith('/events/batch')) return { ok: true, status: 200, text: async () => '{}' };
    const body = JSON.parse(options.body);
    const seqs = body.payload.events.map(item => item.seq);
    sent.push(seqs);
    await new Promise(resolve => setTimeout(resolve, 10));
    return { ok: true, status: 200, text: async () => JSON.stringify({ ack_seq: Math.max(...seqs), received: seqs.length }) };
  };
  try {
    await Promise.all(Array.from({ length: 20 }, (_, index) =>
      client.outbox.append({ type: 'attempt.observed', payload: { index } })));
    const first = client.flushEvents();
    await Promise.all(Array.from({ length: 10 }, (_, index) =>
      client.outbox.append({ type: 'plugin.heartbeat', payload: { index } })));
    await Promise.all([first, client.flushEvents()]);
    assert.deepEqual(sent.flat(), Array.from({ length: 30 }, (_, index) => index + 1));
    assert.equal(client.outbox.pending().length, 0);
    assert.equal(client.outbox.ackedSeq, 30);
  } finally { globalThis.fetch = originalFetch; }
});

test('control outbox resets the sequence namespace for a new activation without losing unconfirmed events', async () => {
  const { Outbox } = await import('../plugins/conductor-dsh/src/control.js');
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-outbox-activation-'));
  const file = path.join(folder, 'control-outbox.json');
  const oldInstance = 'plugin-old-activation';
  const old = new Outbox({ file, instanceId: oldInstance, logger: { warn: () => {}, info: () => {} } });
  const events = [];
  for (let index = 0; index < 4; index++) {
    events.push(await old.append({ type: index === 0 ? 'attempt.observed' : 'plugin.heartbeat',
      payload: { index } }));
  }
  await old.markSent(events.slice(0, 2).map(item => item.event_id));
  await old.acknowledge(1);
  const unconfirmed = old.pending().map(item => ({ event_id: item.event_id, type: item.type, data: item.data }));
  assert.deepEqual(old.pending().map(item => item.seq), [2, 3, 4]);
  const stored = JSON.parse(await fs.readFile(file, 'utf8'));
  assert.equal(stored.plugin_instance_id, oldInstance);
  assert.equal(stored.acked_seq, 1);

  const next = new Outbox({ file, instanceId: 'plugin-new-activation', logger: { warn: () => {}, info: () => {} } });
  await next.load();
  assert.equal(next.ackedSeq, 0, 'the new instance must not inherit the old ack floor');
  assert.equal(next.nextSeq, 4);
  assert.equal(next.activationReset, true);
  assert.equal(next.previousInstanceId, oldInstance);
  assert.deepEqual(next.pending().map(item => item.seq), [1, 2, 3]);
  assert.deepEqual(next.pending().map(item => ({ event_id: item.event_id, type: item.type, data: item.data })),
    unconfirmed);
  assert.ok(next.pending().every(item => item.sent === false), 'renumbered events are unsent in the new namespace');
  const persisted = JSON.parse(await fs.readFile(file, 'utf8'));
  assert.equal(persisted.plugin_instance_id, 'plugin-new-activation');
  assert.equal(persisted.acked_seq, 0);
  assert.deepEqual(persisted.entries.map(item => item.seq), [1, 2, 3]);

  const same = new Outbox({ file, instanceId: 'plugin-new-activation', logger: { warn: () => {}, info: () => {} } });
  await same.load();
  assert.equal(same.activationReset, false);
  assert.deepEqual(same.pending().map(item => item.seq), [1, 2, 3]);
});

test('control outbox closes a never-sent sequence hole without reopening it', async () => {
  const { Outbox } = await import('../plugins/conductor-dsh/src/control.js');
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-outbox-hole-'));
  const instanceId = 'instance-hole';
  const now = Date.now() / 1000;
  const make = (seq, sent) => ({ seq, event_id: `event-${seq}`, occurred_at: now, type: 'attempt.observed',
    entity: null, data: { seq }, request_id: null, message_id: `message-${seq}`, sent });
  const file = path.join(folder, 'control-outbox.json');
  await fs.writeFile(file, JSON.stringify({ version: 1, plugin_instance_id: instanceId, next_seq: 10,
    acked_seq: 0, gaps: 0, entries: [make(2, false), make(3, false)] }));
  const outbox = new Outbox({ file, instanceId, logger: { warn: () => {}, info: () => {} } });
  await outbox.load();
  assert.deepEqual(outbox.pending().map(item => item.seq), [1, 2]);
  assert.equal(outbox.nextSeq, 3, 'next_seq must follow the renumbered window, not the old hole');
  const appended = await outbox.append({ type: 'plugin.heartbeat', payload: {} });
  assert.equal(appended.seq, 3);
  assert.deepEqual(outbox.pending().map(item => item.seq), [1, 2, 3]);

  // A hole containing a possibly-sent event is never renumbered.
  const blockedFile = path.join(folder, 'blocked-outbox.json');
  await fs.writeFile(blockedFile, JSON.stringify({ version: 1, plugin_instance_id: 'instance-blocked',
    next_seq: 10, acked_seq: 0, gaps: 0, entries: [make(2, true), make(3, false)] }));
  const blocked = new Outbox({ file: blockedFile, instanceId: 'instance-blocked',
    logger: { warn: () => {}, info: () => {} } });
  await blocked.load();
  assert.deepEqual(blocked.pending().map(item => item.seq), [2, 3]);
  assert.match(blocked.blockedReason, /sequence_hole/);
  assert.equal(blocked.nextBatch().length, 0);
});

test('control outbox selects and marks a batch in one mutation under a delayed persist', async () => {
  const { ControlClient } = await import('../plugins/conductor-dsh/src/control.js');
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-outbox-flush-race-'));
  const file = path.join(project, '.conductor', 'dsh', 'control-outbox.json');
  await fs.mkdir(path.dirname(file), { recursive: true });
  const now = Date.now() / 1000;
  const entries = Array.from({ length: 500 }, (_, index) => ({
    seq: index + 1,
    event_id: index === 499 ? 'critical-receipt' : `old-heartbeat-${index + 1}`,
    occurred_at: now,
    type: index === 499 ? 'attempt.observed' : 'plugin.heartbeat',
    entity: null,
    data: { index },
    sent: false,
  }));
  await fs.writeFile(file, JSON.stringify({ version: 1, plugin_instance_id: 'instance-flush-race',
    next_seq: 501, acked_seq: 0, gaps: 0, entries }));
  const client = new ControlClient({ ctx: {}, config: {}, project,
    identity: { instanceId: 'instance-flush-race', profileId: 'profile-flush-race', registerPayload: extra => extra },
    health: { set: () => {}, get: () => ({}) }, logger: { warn: () => {}, info: () => {}, debug: () => {} } });
  await client.outbox.load();
  client.descriptor = { version: 1, api_version: 'bridge-control/1', base_url: 'http://127.0.0.1:9',
    project_id: 'project-flush-race', plugin_token: 'token', instance_id: 'server-flush-race',
    expires_at: Date.now() / 1000 + 60 };
  client.connection = { connection_id: 'connection-flush-race', heartbeat_seconds: 2, stale_after_seconds: 10 };
  const transmitted = [];
  const originalFetch = globalThis.fetch;
  const originalRename = fs.rename;
  let release, entered;
  const gate = new Promise(resolve => { release = resolve; });
  const atRename = new Promise(resolve => { entered = resolve; });
  let held = false;
  const target = path.resolve(file);
  fs.rename = async (source, destination) => {
    if (!held && path.resolve(destination) === target) { held = true; entered(); await gate; }
    return originalRename(source, destination);
  };
  globalThis.fetch = async (url, options) => {
    if (!String(url).endsWith('/events/batch')) return { ok: true, status: 200, text: async () => '{}' };
    const body = JSON.parse(options.body);
    transmitted.push(...body.payload.events);
    return { ok: true, status: 200, text: async () => JSON.stringify({
      ack_seq: Math.max(...body.payload.events.map(item => item.seq)),
      received: body.payload.events.length }) };
  };
  try {
    const prior = client.outbox.persist();
    await atRename;
    const producer = client.outbox.append({ type: 'plugin.heartbeat', payload: { new: true } });
    const flushing = client.flushEvents();
    await new Promise(resolve => setTimeout(resolve, 20));
    release();
    await Promise.all([prior, producer, flushing]);
    const stored = JSON.parse(await fs.readFile(file, 'utf8'));
    assert.ok(transmitted.some(item => item.event_id === 'critical-receipt'),
      'the critical receipt must be transmitted, not dropped by a compaction that ran after batch selection');
    assert.equal(transmitted.length, 2);
    assert.equal(stored.acked_seq, 2);
    assert.equal(stored.entries.length, 0);
    assert.equal(client.outbox.pending().length, 0);
  } finally {
    fs.rename = originalRename;
    globalThis.fetch = originalFetch;
  }
});

test('control outbox resends possibly delivered events under the same sequence after a lost response', async () => {
  const { ControlClient } = await import('../plugins/conductor-dsh/src/control.js');
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-outbox-lost-response-'));
  await fs.mkdir(path.join(project, '.conductor'), { recursive: true });
  const client = new ControlClient({ ctx: {}, config: {}, project,
    identity: { instanceId: 'instance-lost-response', profileId: 'profile-lost', registerPayload: extra => extra },
    health: { set: () => {}, get: () => ({}) }, logger: { warn: () => {}, info: () => {}, debug: () => {} } });
  client.descriptor = { version: 1, api_version: 'bridge-control/1', base_url: 'http://127.0.0.1:9',
    project_id: 'project-lost', plugin_token: 'token', instance_id: 'server-lost',
    expires_at: Date.now() / 1000 + 60 };
  client.connection = { connection_id: 'connection-lost', heartbeat_seconds: 2, stale_after_seconds: 10 };
  const attempts = [];
  let fail = true;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    if (!String(url).endsWith('/events/batch')) return { ok: true, status: 200, text: async () => '{}' };
    const body = JSON.parse(options.body);
    const events = body.payload.events;
    attempts.push(events.map(item => ({ seq: item.seq, event_id: item.event_id })));
    if (fail) {
      fail = false;
      throw new TypeError('fetch failed', { cause: { code: 'ECONNRESET' } });
    }
    return { ok: true, status: 200,
      text: async () => JSON.stringify({ ack_seq: Math.max(...events.map(item => item.seq)), received: events.length }) };
  };
  try {
    await client.outbox.append({ type: 'attempt.observed', payload: { one: 1 } });
    await client.outbox.append({ type: 'attempt.observed', payload: { two: 2 } });
    await assert.rejects(client.flushEvents(), /control call/);
    assert.equal(client.outbox.pending().length, 2);
    assert.ok(client.outbox.pending().every(item => item.sent === true),
      'a response-loss retry must keep the possibly-delivered marker');
    const firstIds = client.outbox.pending().map(item => item.event_id);
    const result = await client.flushEvents();
    assert.equal(result.acked_seq, 2);
    assert.equal(client.outbox.pending().length, 0);
    assert.equal(attempts.length, 2);
    assert.deepEqual(attempts[0], attempts[1], 'the retry must reuse seq and event_id');
    assert.deepEqual(attempts[0].map(item => item.seq), [1, 2]);
    assert.deepEqual(attempts[0].map(item => item.event_id), firstIds);
  } finally { globalThis.fetch = originalFetch; }
});

test('control snapshot cadence renews idle sessions, same-revision catalog expiry and a restarted service', async () => {
  const { SnapshotCadence } = await import('../plugins/conductor-dsh/src/control.js');
  const cadence = new SnapshotCadence();
  const sessions = { revision: 'sha256:sessions-1' };
  assert.equal(cadence.sessionsDue({ revision: sessions.revision, now: 100, staleAfter: 10 }), true);
  cadence.markSessions({ revision: sessions.revision, now: 100 });
  assert.equal(cadence.sessionsDue({ revision: sessions.revision, now: 104, staleAfter: 10 }), false);
  assert.equal(cadence.sessionsDue({ revision: sessions.revision, now: 105, staleAfter: 10 }), true,
    'an unchanged session revision must still be renewed before the 10 s server TTL');
  cadence.markSessions({ revision: sessions.revision, now: 105 });
  assert.equal(cadence.sessionsDue({ revision: sessions.revision, now: 110, staleAfter: 10 }), true);
  assert.equal(cadence.sessionsDue({ revision: sessions.revision, now: 106, staleAfter: 2 }), true,
    'a shorter negotiated stale window renews sooner');

  const catalog = { revision: 'sha256:catalog-1', signature: 'sha256:payload-1' };
  assert.equal(cadence.catalogDue({ ...catalog, now: 200 }), true);
  cadence.markCatalog({ ...catalog, now: 200 });
  assert.equal(cadence.catalogDue({ ...catalog, now: 201 }), false);
  assert.equal(cadence.catalogDue({ revision: catalog.revision, signature: 'sha256:payload-2', now: 201 }), true,
    'same catalog_revision with a new expires_at/generated_at must be published');
  cadence.markCatalog({ revision: catalog.revision, signature: 'sha256:payload-2', now: 201 });
  assert.equal(cadence.catalogDue({ revision: catalog.revision, signature: 'sha256:payload-2', now: 231 }), true,
    'an unchanged catalog is renewed on the bounded interval');

  cadence.reset();
  assert.equal(cadence.sessionsDue({ revision: sessions.revision, now: 300, staleAfter: 10 }), true,
    'a restarted service has no snapshots in memory, so reset forces republishing');
  assert.equal(cadence.catalogDue({ revision: catalog.revision, signature: 'sha256:payload-2', now: 300 }), true);
});

test('control rediscovers a restarted service on a new loopback endpoint with a rotated token', async () => {
  const { ControlClient } = await import('../plugins/conductor-dsh/src/control.js');
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-control-restart-'));
  const discovery = path.join(project, '.conductor', 'bridge-control.json');
  await fs.mkdir(path.dirname(discovery), { recursive: true });
  const writeDiscovery = (instance, port, token) => fs.writeFile(discovery, JSON.stringify({
    version: 1, instance_id: instance, base_url: `http://127.0.0.1:${port}`,
    api_version: 'bridge-control/1', project_id: 'project-restart', plugin_token: token,
    expires_at: Date.now() / 1000 + 300,
  }));
  await writeDiscovery('server-a', 10001, 'token-a');
  const client = new ControlClient({ ctx: {}, config: {}, project,
    identity: { instanceId: 'plugin-restart', profileId: 'profile-restart', registerPayload: extra => extra },
    health: { set: () => {}, get: () => ({}) }, logger: { warn: () => {}, info: () => {}, debug: () => {} } });
  const calls = [];
  const ok = value => ({ ok: true, status: 200, text: async () => JSON.stringify(value) });
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const text = String(url);
    calls.push({ url: text, authorization: options.headers.authorization });
    const base = text.split('/api/')[0];
    if (base.includes(':10001')) {
      if (text.includes('/register')) {
        return ok({ connection_id: 'connection-a', accepted_version: 1,
          accepted_capabilities: ['control.v1'], heartbeat_seconds: 2, stale_after_seconds: 10,
          server_instance_id: 'server-a' });
      }
      throw new TypeError('fetch failed', { cause: { code: 'ECONNREFUSED' } });
    }
    if (text.includes('/register')) {
      return ok({ connection_id: 'connection-b', accepted_version: 1,
        accepted_capabilities: ['control.v1'], heartbeat_seconds: 2, stale_after_seconds: 10,
        server_instance_id: 'server-b' });
    }
    if (text.includes('/events/batch')) {
      const body = JSON.parse(options.body);
      return ok({ ack_seq: Math.max(...body.payload.events.map(item => item.seq)),
        received: body.payload.events.length });
    }
    return ok({ ok: true, revision: 'rev-1' });
  };
  try {
    await client.register({ capabilities: ['sessions.v1', 'models.v1'],
      owner: { pid: 1, process_started_at: 1, lock_owner: 'owner' }, mode: 'executor' });
    assert.equal(client.connection.connection_id, 'connection-a');
    await client.outbox.append({ type: 'plugin.heartbeat', payload: { owner: 'owner' } });

    await writeDiscovery('server-b', 10002, 'token-b');
    await assert.rejects(client.publishSnapshot('sessions.snapshot', { revision: 'rev-1', sessions: [] }),
      /re-registration required/);
    assert.equal(client.connection, null);
    assert.equal(client.reconnectRequested, true);
    assert.equal(client.descriptor, null);

    const connection = await client.register({ capabilities: ['sessions.v1', 'models.v1'],
      owner: { pid: 1, process_started_at: 1, lock_owner: 'owner' }, mode: 'executor' });
    assert.equal(connection.connection_id, 'connection-b');
    assert.equal(client.descriptor.base_url, 'http://127.0.0.1:10002');
    await client.publishSnapshot('sessions.snapshot', { revision: 'rev-1', sessions: [] });
    const flushed = await client.flushEvents();
    assert.equal(flushed.acked_seq, 1);
    assert.ok(calls.some(call => call.url.startsWith('http://127.0.0.1:10001/')
      && call.authorization === 'Bearer token-a'));
    assert.ok(calls.some(call => call.url.startsWith('http://127.0.0.1:10002/')
      && call.authorization === 'Bearer token-b'));
  } finally { globalThis.fetch = originalFetch; }
});

test('control heartbeat renews idle snapshots and re-registers after a service restart', async () => {
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-control-live-'));
  await fs.mkdir(path.join(project, '.conductor'), { recursive: true });
  const parent = { id: 'session-control-parent', status: 'idle',
    session: { header: { cwd: project, parentSession: null } } };
  const stops = [], warnings = [], listeners = new Map();
  let created = 0;
  const emit = (name, ...args) => { for (const listener of listeners.get(name) ?? []) listener(...args); };
  const ctx = {
    logger: { info: () => {}, warn: message => warnings.push(String(message)), error: () => {}, debug: () => {} },
    effect: effect => stops.push(effect()),
    on: (name, fn) => {
      const list = listeners.get(name) ?? [];
      list.push(fn);
      listeners.set(name, list);
      return () => { const index = list.indexOf(fn); if (index >= 0) list.splice(index, 1); };
    },
    get: name => name === 'llm'
      ? { listProviders: () => [{ id: 'p' }], listModels: () => [{ id: 'm' }], resolveModelInfo: () => ({}) }
      : name === 'agentPresets' ? { mount: async () => {} } : undefined,
    agents: { list: () => [parent], get: () => parent,
      create: async () => { created += 1; throw Error('control plane must never dispatch a native task'); } },
  };
  const discovery = path.join(project, '.conductor', 'bridge-control.json');
  const writeDiscovery = (instance, port, token) => fs.writeFile(discovery, JSON.stringify({
    version: 1, instance_id: instance, base_url: `http://127.0.0.1:${port}`,
    api_version: 'bridge-control/1', project_id: 'project-control-live', plugin_token: token,
    expires_at: Date.now() / 1000 + 300,
  }));
  await writeDiscovery('server-a', 10011, 'token-a');
  const snapshots = [], registers = [], batches = [];
  let restarted = false;
  const ok = value => ({ ok: true, status: 200, text: async () => JSON.stringify(value) });
  const connection = (id, server) => ({ connection_id: id, accepted_version: 1,
    accepted_capabilities: ['sessions.v1', 'models.v1', 'execution.mailbox.v1', 'control.v1'],
    heartbeat_seconds: 2, stale_after_seconds: 2, server_instance_id: server });
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const text = String(url);
    const base = text.split('/api/')[0];
    const body = options?.body ? JSON.parse(options.body) : null;
    if (base.includes(':10011')) {
      if (restarted) throw new TypeError('fetch failed', { cause: { code: 'ECONNREFUSED' } });
      if (text.includes('/register')) {
        registers.push({ server: 'a', token: options.headers.authorization });
        return ok(connection('connection-a', 'server-a'));
      }
      if (text.includes('/snapshots')) {
        snapshots.push({ server: 'a', type: body.type, payload: body.payload });
        return ok({ ok: true, revision: body.payload.revision ?? body.payload.catalog_revision });
      }
      if (text.includes('/events/batch')) {
        const seqs = body.payload.events.map(item => item.seq);
        batches.push({ server: 'a', seqs });
        return ok({ ack_seq: Math.max(...seqs), received: seqs.length });
      }
      if (text.includes('/commands')) {
        await new Promise(resolve => setTimeout(resolve, 50));
        return ok({ commands: [] });
      }
      return ok({});
    }
    if (base.includes(':10012')) {
      if (text.includes('/register')) {
        registers.push({ server: 'b', token: options.headers.authorization });
        return ok(connection('connection-b', 'server-b'));
      }
      if (text.includes('/snapshots')) {
        snapshots.push({ server: 'b', type: body.type, payload: body.payload });
        return ok({ ok: true, revision: body.payload.revision ?? body.payload.catalog_revision });
      }
      if (text.includes('/events/batch')) {
        const seqs = body.payload.events.map(item => item.seq);
        batches.push({ server: 'b', seqs });
        return ok({ ack_seq: Math.max(...seqs), received: seqs.length });
      }
      if (text.includes('/commands')) {
        await new Promise(resolve => setTimeout(resolve, 50));
        return ok({ commands: [] });
      }
      return ok({});
    }
    throw new TypeError('unexpected control endpoint ' + text);
  };
  try {
    await apply(ctx, { project, enabled: true, mode: 'executor' });
    await until(async () => snapshots.filter(item => item.server === 'a' && item.type === 'sessions.snapshot'),
      items => items.length >= 3);
    const idle = snapshots.filter(item => item.server === 'a' && item.type === 'sessions.snapshot');
    assert.equal(new Set(idle.map(item => item.payload.revision)).size, 1,
      'an idle session revision must be renewed, not replaced by a different projection');
    const beforeCatalog = snapshots.filter(item => item.server === 'a' && item.type === 'catalog.snapshot');
    assert.ok(beforeCatalog.length >= 1);

    // Same catalog_revision, new generated_at/expires_at after a collector
    // refresh: the payload signature, not the revision alone, must trigger it.
    emit('llm/adapters-updated');
    await until(async () => snapshots.filter(item => item.server === 'a' && item.type === 'catalog.snapshot'),
      items => items.length > beforeCatalog.length);
    const catalog = snapshots.filter(item => item.server === 'a' && item.type === 'catalog.snapshot');
    assert.equal(new Set(catalog.map(item => item.payload.catalog_revision)).size, 1);
    assert.ok(new Set(catalog.map(item => item.payload.expires_at)).size >= 2,
      'the republished catalog must carry the refreshed expiry');

    // The old service stops and a new instance with a rotated token appears on
    // a different loopback port. The heartbeat must rediscover and re-register,
    // republish both snapshots, and keep using the same durable outbox.
    restarted = true;
    await writeDiscovery('server-b', 10012, 'token-b');
    await until(async () => registers.slice(), items => items.some(item => item.server === 'b'));
    await until(async () => snapshots.filter(item => item.server === 'b'), items => items.length >= 2);
    assert.ok(snapshots.some(item => item.server === 'b' && item.type === 'sessions.snapshot'));
    assert.ok(snapshots.some(item => item.server === 'b' && item.type === 'catalog.snapshot'));
    assert.equal(registers.find(item => item.server === 'b').token, 'Bearer token-b');
    assert.ok(warnings.length >= 0);
    assert.equal(created, 0, 'a control-plane reconnect must not dispatch a native task');
    const presence = await until(async () => JSON.parse(await fs.readFile(
      path.join(project, '.conductor/dsh/presence.json'), 'utf8')),
    item => item.control_plane?.connection_id === 'connection-b');
    assert.equal(presence.control_plane.registered, true);
  } finally {
    globalThis.fetch = originalFetch;
    for (const stop of stops.splice(0)) await stop();
  }
});

test('control receipts speak the server vocabulary and never invent success', async () => {
  const { receiptStatus, ControlClient } = await import('../plugins/conductor-dsh/src/control.js');
  assert.equal(receiptStatus('accepted'), 'received');
  assert.equal(receiptStatus('blocked'), 'failed');
  assert.equal(receiptStatus('succeeded'), 'succeeded');
  assert.equal(receiptStatus('not-a-status'), 'unknown');
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-receipt-'));
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const route = String(url);
    if (options.method === 'GET') {
      return { ok: true, status: 200, text: async () => JSON.stringify({ commands: [
        { command_id: 'command-1', command_seq: 1, operation_id: 'op-1', type: 'mcp.status' },
        { command_id: 'command-2', command_seq: 2, operation_id: 'op-2', type: 'mcp.reconnect' }] }) };
    }
    calls.push({ route, body: JSON.parse(options.body) });
    return { ok: true, status: 200, text: async () => '{"ok":true}' };
  };
  const client = new ControlClient({ ctx: {}, config: {}, project,
    identity: { instanceId: 'plugin-receipt', profileId: 'profile-receipt', registerPayload: extra => extra },
    health: { set: () => {}, get: () => ({}) }, logger: { warn: () => {} } });
  client.descriptor = { version: 1, api_version: 'bridge-control/1', base_url: 'http://127.0.0.1:1',
    project_id: 'project-receipt', plugin_token: 'token', expires_at: Date.now() / 1000 + 60 };
  client.connection = { connection_id: 'connection-receipt' };
  try {
    const result = await client.pollCommands({ waitSeconds: 0, signal: undefined, onCommand: async command =>
      command.command_id === 'command-1'
        ? { status: 'accepted', operation_id: command.operation_id, result: { drained: true }, error: null }
        : { status: 'blocked', operation_id: command.operation_id, result: null,
            error: { code: 'external_host_action_required', message: 'cursor owns its client' } } });
    assert.equal(result.commands, 2);
    assert.deepEqual(calls.map(call => call.route), [
      'http://127.0.0.1:1/api/bridge/v1/commands/command-1/result',
      'http://127.0.0.1:1/api/bridge/v1/commands/command-2/result']);
    assert.equal(calls[0].body.protocol, 'conductor-dsh-control');
    assert.equal(calls[0].body.type, 'command.result');
    assert.equal(calls[0].body.payload.status, 'received');
    assert.equal(calls[0].body.payload.operation_id, 'op-1');
    assert.deepEqual(calls[0].body.payload.result, { drained: true });
    assert.equal(calls[1].body.payload.status, 'failed');
    assert.equal(calls[1].body.payload.error.code, 'external_host_action_required');
    // A duplicate delivery re-sends the same receipt instead of re-running.
    const before = calls.length;
    assert.equal(await client.pollCommands({ waitSeconds: 0, onCommand: () => assert.fail('must not re-run') }).then(x => x.commands), 2);
    assert.equal(calls.length, before + 2);
  } finally { globalThis.fetch = original; }
});

test('approval client binds fingerprint, obeys cancellation and acknowledges only explicitly', async () => {
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-approval-client-'));
  await fs.mkdir(path.join(project, '.conductor'));
  const file = path.join(project, '.conductor', 'approval-bridge.json');
  await fs.writeFile(file, JSON.stringify({ version: 1, url: 'http://127.0.0.1:12345', token: 'test-token' }));
  const original = globalThis.fetch, calls = [];
  const item = { approval_id: 'test', fingerprint: 'sha-test', expires_at: Date.now() / 1000 + 30 };
  let altered = false;
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    assert.equal(options.headers.Authorization, 'Bearer test-token');
    return { ok: true, json: async () => ({ ...item, fingerprint: altered ? 'different' : item.fingerprint,
      status: options.method === 'GET' ? 'decided' : 'pending', decision: { outcome: 'rejected' } }) };
  };
  try {
    const client = await connectApprovalBridge(project);
    assert.equal((await client.submit({ version: 1 })).fingerprint, item.fingerprint);
    assert.equal(await client.wait(item), 'rejected');
    assert.equal(calls.filter(c => c.url.endsWith('/ack')).length, 0);
    await client.acknowledge(item, 'rejected');
    assert.equal(calls.filter(c => c.url.endsWith('/ack')).length, 1);
    altered = true;
    await assert.rejects(client.wait(item), /fingerprint changed/);
    const before = calls.length;
    await assert.rejects(client.wait(item, AbortSignal.abort()));
    assert.equal(calls.length, before);
    await fs.writeFile(file, JSON.stringify({ version: 1, url: 'https://remote.example', token: 'test-token' }));
    await assert.rejects(connectApprovalBridge(project), /invalid approval bridge/);
  } finally { globalThis.fetch = original; }
});

test('approval wait rediscovers the restarted service without approving or replaying native work', async () => {
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-approval-restart-'));
  await fs.mkdir(path.join(project, '.conductor'));
  const file = path.join(project, '.conductor/approval-bridge.json');
  await fs.writeFile(file, JSON.stringify({ version: 1, url: 'http://127.0.0.1:12345', token: 'old' }));
  const original = globalThis.fetch, calls = [];
  const item = { approval_id: 'pending', fingerprint: 'unchanged', expires_at: Date.now() / 1000 + 10 };
  globalThis.fetch = async (url, options) => {
    calls.push(options.method);
    if (calls.length === 1) {
      await fs.writeFile(file, JSON.stringify({ version: 1, url: 'http://127.0.0.1:12346', token: 'new' }));
      throw new TypeError('fetch failed', { cause: { code: 'ECONNREFUSED' } });
    }
    if (calls.length === 2) {
      await fs.writeFile(file, JSON.stringify({ version: 1, url: 'http://127.0.0.1:12346', token: 'newer' }));
      return { ok: false, status: 401, json: async () => ({ error: 'unauthorized' }) };
    }
    assert.ok(url.startsWith('http://127.0.0.1:12346/'));
    assert.equal(options.headers.Authorization, 'Bearer newer');
    return { ok: true, json: async () => ({ ...item, status: 'decided', decision: { outcome: 'rejected' } }) };
  };
  try {
    const client = await connectApprovalBridge(project);
    assert.equal(await client.wait(item), 'rejected');
    assert.deepEqual(calls, ['GET', 'GET', 'GET']);
  } finally { globalThis.fetch = original; }
});

test('offline installation preserves foreign profile entries and refuses overwrite', async () => {
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-install-'));
  const profile = path.join(folder, 'desktop'), project = path.join(folder, 'project');
  await fs.mkdir(path.join(profile, 'node_modules'), { recursive: true });
  await fs.mkdir(project);
  const original = JSON.stringify({ name: 'fixture', private: true, dependencies: { unrelated: 'file:kept' },
    dsh: { profile: { bundles: ['unrelated'] } }, retained: { model: 'unchanged' } });
  const patch = '# user configuration\n- id: unrelated\n  disabled: false\n';
  await fs.writeFile(path.join(profile, 'package.json'), original);
  await fs.writeFile(path.join(profile, 'cordis.patch.yml'), patch);
  const command = [path.resolve('scripts/install-dsh-plugin.mjs'), '--profile=' + profile, '--project=' + project];
  const invoke = apply => spawnSync(process.execPath, [...command, ...(apply ? ['--apply'] : [])], { encoding: 'utf8', windowsHide: true });
  const dry = invoke(false);
  assert.equal(dry.status, 0, dry.stderr);
  assert.equal(await fs.readFile(path.join(profile, 'package.json'), 'utf8'), original);
  const installed = invoke(true);
  assert.equal(installed.status, 0, installed.stderr);
  const manifestText = await fs.readFile(path.join(profile, 'package.json'), 'utf8');
  const manifest = JSON.parse(manifestText);
  assert.deepEqual(manifest.dsh.profile.bundles, ['unrelated', 'conductor-dsh']);
  assert.equal(manifest.dependencies.unrelated, 'file:kept');
  assert.equal(manifest.retained.model, 'unchanged');
  const updatedPatch = await fs.readFile(path.join(profile, 'cordis.patch.yml'), 'utf8');
  assert.ok(updatedPatch.startsWith(patch.trimEnd()));
  assert.ok(updatedPatch.includes(JSON.stringify(await fs.realpath(project))));
  const release = path.join(profile, 'plugin-packages', 'conductor-dsh-0.2.0');
  assert.equal(await fs.readFile(path.join(release, 'src/index.js'), 'utf8'), await fs.readFile('plugins/conductor-dsh/src/index.js', 'utf8'));
  assert.equal(await fs.readFile(path.join(release, 'approval-client.mjs'), 'utf8'), await fs.readFile('plugins/conductor-dsh/approval-client.mjs', 'utf8'));
  const backups = path.join(profile, '.plugin-manager', 'conductor-backups');
  const [stamp] = await fs.readdir(backups);
  assert.equal(await fs.readFile(path.join(backups, stamp, 'package.json'), 'utf8'), original);
  assert.equal(await fs.readFile(path.join(backups, stamp, 'cordis.patch.yml'), 'utf8'), patch);
  const repeat = invoke(true);
  assert.notEqual(repeat.status, 0);
  assert.equal(await fs.readFile(path.join(profile, 'package.json'), 'utf8'), manifestText);
  // Upgrade an older package that predates the optional approval client.
  for (const folder of [release, path.join(profile, 'node_modules/conductor-dsh')])
    await fs.unlink(path.join(folder, 'approval-client.mjs'));
  const upgrade = spawnSync(process.execPath, [...command, '--upgrade', '--apply'], { encoding: 'utf8', windowsHide: true });
  assert.equal(upgrade.status, 0, upgrade.stderr);
  for (const folder of [release, path.join(profile, 'node_modules/conductor-dsh')])
    assert.equal(await fs.readFile(path.join(folder, 'approval-client.mjs'), 'utf8'), await fs.readFile('plugins/conductor-dsh/approval-client.mjs', 'utf8'));
  const upgradedPatch = await fs.readFile(path.join(profile, 'cordis.patch.yml'), 'utf8');
  assert.ok(upgradedPatch.includes('    autoDiscover: true'));
  assert.ok(upgradedPatch.startsWith(patch.trimEnd()));
  assert.equal(await fs.readFile(path.join(profile, 'package.json'), 'utf8'), manifestText);
  const runtimeFile = path.join(profile, 'node_modules/conductor-dsh/src/index.js');
  const patched = (await fs.readFile(runtimeFile, 'utf8')) + '\n// reviewed temporary patch\n';
  await fs.writeFile(runtimeFile, patched);
  const drift = spawnSync(process.execPath, [...command, '--upgrade', '--apply'], { encoding: 'utf8', windowsHide: true });
  assert.notEqual(drift.status, 0);
  assert.equal(await fs.readFile(runtimeFile, 'utf8'), patched);
  const reconcile = spawnSync(process.execPath, [...command, '--upgrade', '--apply',
    '--expected-runtime-sha256=' + createHash('sha256').update(patched).digest('hex')], { encoding: 'utf8', windowsHide: true });
  assert.equal(reconcile.status, 0, reconcile.stderr);
  assert.equal(await fs.readFile(runtimeFile, 'utf8'), await fs.readFile(path.join(release, 'src/index.js'), 'utf8'));
  const mailbox = path.join(project, '.conductor', 'dsh');
  await fs.mkdir(mailbox, { recursive: true });
  await fs.writeFile(path.join(mailbox, 'active.state.json'), JSON.stringify({ status: 'blocked' }));
  const busyUpgrade = spawnSync(process.execPath, [...command, '--upgrade', '--apply'], { encoding: 'utf8', windowsHide: true });
  assert.notEqual(busyUpgrade.status, 0);
  assert.equal(await fs.readFile(path.join(profile, 'cordis.patch.yml'), 'utf8'), upgradedPatch);
});

async function until(read, predicate) {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    try { const data = await read(); if (predicate(data)) return data; } catch {}
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  throw Error('timed out waiting for native fixture state');
}

test('queued cancellation records an empty and drained native execution', async () => {
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-queued-cancel-'));
  const root = path.join(project, '.conductor/dsh');
  await fs.mkdir(root, { recursive: true });
  await fs.writeFile(path.join(root, 'queued-a1.request.json'), JSON.stringify({ version: 1, attempt_id: 'queued-a1' }));
  await fs.writeFile(path.join(root, 'queued-a1.cancel'), '');
  const stops = [];
  const ctx = { logger: { warn: message => assert.fail(message) }, effect: effect => stops.push(effect()),
    agents: { list: () => [], create: () => assert.fail('cancelled request must never create a native Agent') } };
  await apply(ctx, { project, maxActive: 1 });
  try {
    const state = await until(async () => JSON.parse(await fs.readFile(path.join(root, 'queued-a1.state.json'), 'utf8')),
      state => state.status === 'cancelled');
    assert.equal(state.drained, true);
    assert.deepEqual(state.pending_approval_ids, []);
    assert.deepEqual(state.pending_approvals, []);
    assert.equal(state.native_tool_calls, 0);
    assert.equal(state.native_tool_results, 0);
  } finally { for (const stop of stops) await stop(); }
});

for (const cancel of [false, true]) test('native mailbox ' + (cancel ? 'cancels and drains' : 'completes and never replays'), async () => {
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-native-'));
  const root = path.join(project, '.conductor', 'dsh');
  await fs.mkdir(root, { recursive: true });
  const parent = { id: 'parent', session: { header: { cwd: project } } };
  const disposers = [], created = [];
  let disposed = false, nativeCancel = false, sessionListener, createdAgent, nativeEvents;
  const ctx = { logger: { warn: message => assert.fail(message) }, get: () => ({ mount: async () => {} }),
    effect: effect => disposers.push(effect()),
    agents: { get: id => id === 'parent' ? parent : null, list: () => [parent],
      create: async options => {
        created.push(options);
        await options.setup({});
        let release;
        const idle = cancel ? new Promise(resolve => { release = resolve; }) : Promise.resolve();
        nativeEvents = [{ type: 'request/header', time: Date.now(), data: { header: { config: { provider: 'p', model: 'm' } } } }];
        if (!cancel) nativeEvents.push({ type: 'turn/end', time: Date.now(), data: { reason: { kind: 'completed' } } });
        const agent = { id: options.sessionId, ctx: { on: (name, listener) => {
          if (name === 'session/event') sessionListener = listener;
          return () => {};
        } },
          followup: message => assert.ok(message.content[0].text.includes('task brief')),
          cancel: () => { nativeCancel = true; release?.(); }, whenIdle: () => idle,
          session: { snapshotEvents: () => nativeEvents } };
        createdAgent = agent;
        return { agent, dispose: async () => { disposed = true; } };
      } } };
  const request = { version: 1, attempt_id: 't-a1', parent_session_id: 'parent', cwd: project,
    provider: 'p', model: 'm', prompt: 'task brief' };
  await fs.writeFile(path.join(root, 't-a1.request.json'), JSON.stringify(request));
  await apply(ctx, { project, maxActive: 2 });
  const state = async () => JSON.parse(await fs.readFile(path.join(root, 't-a1.state.json'), 'utf8'));
  try {
    if (cancel) {
      await until(state, x => x.status === 'working');
      nativeEvents.push({ type: 'tool/call', time: Date.now() - 70000,
        data: { callId: 'long-tool', name: 'pwsh', arguments: JSON.stringify({ command: 'secret-command', timeoutMs: 60000 }) } });
      const running = await until(state, x => x.native_progress?.current_tool?.overdue === true);
      assert.equal(running.status, 'working');
      assert.equal(running.drained, false);
      assert.equal(running.native_tool_calls, 1);
      assert.ok(!JSON.stringify(running).includes('secret-command'));
      assert.equal(running.effective_options.model, 'm');
      sessionListener(createdAgent.session, { type: 'approval/asked', data: { id: 'approval-1' } });
      sessionListener(createdAgent.session, { type: 'approval/asked', data: { id: 'approval-2' } });
      await until(state, x => x.status === 'blocked' && x.pending_approval_ids.length === 2);
      sessionListener(createdAgent.session, { type: 'approval/decided', data: { id: 'approval-1' } });
      await until(state, x => x.status === 'blocked' && x.pending_approval_ids.length === 1);
      sessionListener(createdAgent.session, { type: 'approval/decided', data: { id: 'approval-2' } });
      await until(state, x => x.status === 'working');
      nativeEvents.push({ type: 'tool/result', time: Date.now(), data: { message: { toolCallId: 'long-tool', content: 'secret-result' } } });
      await until(state, x => x.native_tool_results === 1 && x.native_progress?.current_tool === null);
      await fs.writeFile(path.join(root, 't-a1.cancel'), '');
    }
    await until(state, x => x.status === (cancel ? 'cancelled' : 'completed'));
    assert.equal(disposed, true);
    assert.equal(nativeCancel, cancel);
    assert.equal(created[0].parentAgent, parent);
    assert.equal(created[0].agentOptions.model, 'm');
    if (cancel) {
      const terminal = await state();
      await new Promise(resolve => setTimeout(resolve, 2100));
      assert.deepEqual(await state(), terminal);  // Heartbeats cannot overwrite a drained terminal state.
    }
  } finally {
    for (const stop of disposers.splice(0)) await stop();
  }
  const rename = fs.rename;
  let collisions = 0;
  if (!cancel && process.platform === 'win32') fs.rename = async (source, target) => {
    if (target === path.join(root, 'presence.json') && collisions < 2) {
      collisions++;
      throw Object.assign(Error('fixture sharing violation'), { code: 'EPERM' });
    }
    return rename(source, target);
  };
  try { await apply(ctx, { project, maxActive: 2 }); }
  finally { fs.rename = rename; }
  if (!cancel && process.platform === 'win32') assert.equal(collisions, 2);
  assert.equal(created.length, 1);
  for (const stop of disposers) await stop();
});

test('global discovery routes two native projects and rejects a foreign parent', async () => {
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-global-'));
  const projects = [path.join(folder, 'a'), path.join(folder, 'b')];
  const parents = projects.map((cwd, i) => ({ id: 'parent-' + i, session: { header: { cwd } } }));
  for (const project of projects) {
    await fs.mkdir(path.join(project, '.conductor'), { recursive: true });
    await fs.writeFile(path.join(project, '.conductor/config.toml'), 'default_executor = "dsh:desktop"\n');
  }
  const stops = [], created = [], visible = [parents[0]];
  let running = 0, peak = 0;
  const ctx = { logger: { warn: message => assert.fail(message) },
    effect: effect => stops.push(effect()), get: () => ({ mount: async () => {} }),
    agents: { list: () => visible, get: id => parents.find(p => p.id === id),
      create: async options => {
        created.push(options);
        running++; peak = Math.max(peak, running);
        return { dispose: async () => { running--; }, agent: { id: options.sessionId,
          ctx: { on: () => () => {} }, followup: () => {}, cancel: () => {},
          whenIdle: () => new Promise(resolve => setTimeout(resolve, 80)),
          session: { snapshotEvents: () => [
            { type: 'turn/end', data: { reason: { kind: 'completed' } } },
            { type: 'request/header', data: { header: { config: { provider: 'p', model: options.agentOptions.model } } } }
          ] } } };
      } } };
  await apply(ctx, { autoDiscover: true, maxActive: 1 });
  const root = project => path.join(project, '.conductor/dsh');
  const read = (project, file) => async () => JSON.parse(await fs.readFile(path.join(root(project), file), 'utf8'));
  try {
    assert.equal((await read(projects[0], 'presence.json')()).sessions[0].session_id, 'parent-0');
    // A project opened after plugin activation is discovered without profile edits.
    visible.push(parents[1]);
    await until(read(projects[1], 'presence.json'), p => p.sessions[0]?.session_id === 'parent-1');
    for (const [i, project] of projects.entries()) {
      await fs.writeFile(path.join(root(project), 'same-a1.request.json'), JSON.stringify({ version: 1,
        attempt_id: 'same-a1', parent_session_id: 'parent-' + i, cwd: project, provider: 'p', model: 'm-' + i, prompt: 'brief' }));
    }
    await Promise.all(projects.map(p => until(read(p, 'same-a1.state.json'), s => s.status === 'completed')));
    assert.equal(created.length, 2);
    assert.equal(peak, 1);
    for (const options of created) assert.equal(options.meta.cwd, options.parentAgent.session.header.cwd);
    await fs.writeFile(path.join(root(projects[0]), 'foreign-a1.request.json'), JSON.stringify({ version: 1,
      attempt_id: 'foreign-a1', parent_session_id: 'parent-1', cwd: projects[0], provider: 'p', model: 'm', prompt: 'brief' }));
    await until(read(projects[0], 'foreign-a1.state.json'), s => s.status === 'failed');
    assert.equal(created.length, 2);
  } finally { for (const stop of stops) await stop(); }
  for (const project of projects) assert.equal((await read(project, 'presence.json')()).updated_at, 0);
});

test('model busy drains, records raw evidence, and cools only the exact route', async () => {
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-busy-'));
  const root = path.join(project, '.conductor/dsh');
  await fs.mkdir(root, { recursive: true });
  const quotaReset = Math.floor(Date.now()/1000) + 7200;
  const historical = JSON.stringify({ status: 'failed', drained: true, failure_class: 'rate_limited',
    provider: 'p', model: 'quota', retry_at: Date.now()/1000-1,
    error: '429 {"reset_at":' + quotaReset*1000 + '}' });
  const historyPath = path.join(root, 'quota-history.state.json');
  await fs.writeFile(historyPath, historical);
  const parent = { id: 'parent', session: { header: { cwd: project } } };
  const stops = [], created = [];
  let simulateBusy = true;
  const ctx = { logger: { warn: message => assert.fail(message) }, effect: effect => stops.push(effect()),
    get: name => name === 'llm' ? { listModels: async () => [{ id: 'available', name: 'Available', apiKey: 'never-publish' }] }
      : { mount: async () => {} }, agents: { list: () => [parent], get: () => parent,
      create: async options => {
        created.push(options);
        return { dispose: async () => {}, agent: { id: options.sessionId,
          ctx: { on: () => () => {} }, cancel: () => {}, followup: () => {},
          whenIdle: async () => {
            if (simulateBusy && options.agentOptions.model === 'busy' && options.agentOptions.provider === 'p')
              throw Error('503 qoder_model_busy {"retryAfterSeconds":30,"nested":"403","subCode":"CALL_COUNT_LIMIT"}');
            if (options.agentOptions.reasoningEffort === 'unsupported') throw Error('model does not support reasoning effort "unsupported"');
          }, session: { snapshotEvents: () => [
            { type: 'turn/end', data: { reason: { kind: 'completed' } } },
            { type: 'request/header', data: { header: { config: options.agentOptions } } }
          ] } } };
      } } };
  const submit = async (attempt, provider, model, effort = null) => {
    await fs.writeFile(path.join(root, attempt + '.request.json'), JSON.stringify({ version: 1, attempt_id: attempt,
      cwd: project, parent_session_id: 'parent', provider, model, execution_options: { reasoning_effort: effort }, prompt: 'brief' }));
    return until(async () => JSON.parse(await fs.readFile(path.join(root, attempt + '.state.json'), 'utf8')),
      state => ['failed', 'completed'].includes(state.status));
  };
  await apply(ctx, { project, maxActive: 1 });
  try {
    const presence = JSON.parse(await fs.readFile(path.join(root, 'presence.json'), 'utf8'));
    assert.equal(presence.cooldowns.find(item => item.model === 'quota')?.retry_at, quotaReset);
    assert.equal(await fs.readFile(historyPath, 'utf8'), historical);
    const failure = await submit('busy-a1', 'p', 'busy');
    assert.equal(failure.failure_class, 'model_busy');
    assert.equal(failure.drained, true);
    assert.equal(failure.retry_after, 30);
    assert.equal(failure.native_tool_calls, 0);
    assert.equal(failure.native_retries, null);
    assert.equal((await fs.readFile(failure.error_path, 'utf8')).includes('CALL_COUNT_LIMIT'), true);
    const prevented = await submit('busy-a2', 'p', 'busy');
    assert.equal(prevented.failure_class, 'model_busy');
    assert.equal(created.length, 1);
    assert.equal((await submit('other-model', 'p', 'available')).status, 'completed');
    assert.equal((await submit('other-provider', 'other', 'busy')).status, 'completed');
    assert.ok(!('reasoningEffort' in created[0].agentOptions));
    assert.equal((await submit('explicit-high', 'p', 'available', 'high')).effective_options.reasoning_effort, 'high');
    const unsupported = await submit('unsupported', 'p', 'available', 'unsupported');
    assert.equal(unsupported.failure_class, 'configuration');
    assert.equal(unsupported.drained, true);
    assert.deepEqual(unsupported.available_models, [{ id: 'available', name: 'Available' }]);
    assert.ok(!JSON.stringify(unsupported).includes('never-publish'));
    assert.equal(classifyFailure('503 qoder_model_busy {\\"retryAfterSeconds\\":30,\\"nested\\":403}').retry_after, 30);
    const clock = Date.now;
    try {
      Date.now = () => clock() + 31000;
      simulateBusy = false;
      assert.equal((await submit('recovered-original-route', 'p', 'busy')).status, 'completed');
    } finally { Date.now = clock; }
  } finally { for (const stop of stops) await stop(); }
});
