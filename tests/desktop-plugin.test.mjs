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
