// Actual plugin lifecycle against an in-memory native Host; no DSH/model process.
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { promises as fs } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';

registerHooks({ resolve(specifier, context, next) {
  const sources = {
    '@deepseek-ai/schemastery': 'const s=()=>({default(){return this}});export default {object:v=>v,string:s,number:s};',
    '@deepseek-ai/dsh-session': 'export const SessionId=x=>x;',
    '@deepseek-ai/dsh-llm': 'export const createUserMessage=x=>x;'
  };
  return specifier in sources ? { url: 'data:text/javascript,' + encodeURIComponent(sources[specifier]), shortCircuit: true } : next(specifier, context);
} });
const { apply } = await import('../plugins/conductor-dsh/src/index.js');
const { connectApprovalBridge } = await import('../plugins/conductor-dsh/approval-client.mjs');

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
});

async function until(read, predicate) {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    try { const data = await read(); if (predicate(data)) return data; } catch {}
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  throw Error('timed out waiting for native fixture state');
}

for (const cancel of [false, true]) test('native mailbox ' + (cancel ? 'cancels and drains' : 'completes and never replays'), async () => {
  const project = await fs.mkdtemp(path.join(os.tmpdir(), 'conductor-native-'));
  const root = path.join(project, '.conductor', 'dsh');
  await fs.mkdir(root, { recursive: true });
  const parent = { id: 'parent', session: { header: { cwd: project } } };
  const disposers = [], created = [];
  let disposed = false, nativeCancel = false, sessionListener, createdAgent;
  const ctx = { logger: { warn: message => assert.fail(message) }, get: () => ({ mount: async () => {} }),
    effect: effect => disposers.push(effect()),
    agents: { get: id => id === 'parent' ? parent : null, list: () => [parent],
      create: async options => {
        created.push(options);
        await options.setup({});
        let release;
        const idle = cancel ? new Promise(resolve => { release = resolve; }) : Promise.resolve();
        const agent = { id: options.sessionId, ctx: { on: (name, listener) => {
          if (name === 'session/event') sessionListener = listener;
          return () => {};
        } },
          followup: message => assert.ok(message.content[0].text.includes('task brief')),
          cancel: () => { nativeCancel = true; release?.(); }, whenIdle: () => idle,
          session: { snapshotEvents: () => [
            { type: 'turn/end', data: { reason: { kind: 'completed' } } },
            { type: 'request/header', data: { header: { config: { provider: 'p', model: 'm' } } } }
          ] } };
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
      sessionListener(createdAgent.session, { type: 'approval/asked', data: { id: 'approval-1' } });
      sessionListener(createdAgent.session, { type: 'approval/asked', data: { id: 'approval-2' } });
      await until(state, x => x.status === 'blocked' && x.pending_approval_ids.length === 2);
      sessionListener(createdAgent.session, { type: 'approval/decided', data: { id: 'approval-1' } });
      await until(state, x => x.status === 'blocked' && x.pending_approval_ids.length === 1);
      sessionListener(createdAgent.session, { type: 'approval/decided', data: { id: 'approval-2' } });
      await until(state, x => x.status === 'working');
      await fs.writeFile(path.join(root, 't-a1.cancel'), '');
    }
    await until(state, x => x.status === (cancel ? 'cancelled' : 'completed'));
    assert.equal(disposed, true);
    assert.equal(nativeCancel, cancel);
    assert.equal(created[0].parentAgent, parent);
    assert.equal(created[0].agentOptions.model, 'm');
  } finally {
    for (const stop of disposers.splice(0)) await stop();
  }
  await apply(ctx, { project, maxActive: 2 });
  assert.equal(created.length, 1);
  for (const stop of disposers) await stop();
});
