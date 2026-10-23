// Opt-in rendered UI check. Uses a separate browser profile and a supplied local panel.
import { spawn } from 'node:child_process';
import { promises as fs } from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';

const url = process.env.CONDUCTOR_PANEL_URL;
assert.ok(url && new URL(url).hostname === '127.0.0.1', 'Supply the loopback panel URL through CONDUCTOR_PANEL_URL');
const output = path.resolve('.run-data/ui/0.2.0');
await fs.mkdir(output, { recursive: true });
const profile = await fs.mkdtemp(path.join(output, 'browser-'));
const executable = process.env.CONDUCTOR_BROWSER || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const browser = spawn(executable, ['--headless=new', '--no-first-run', '--disable-extensions',
  '--disable-background-networking', '--remote-debugging-port=0', '--user-data-dir=' + profile, 'about:blank'],
{ windowsHide: true, stdio: 'ignore' });
let socket, sequence = 0;
const pending = new Map(), exceptions = [], captures = [];
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function waitFor(fn, timeout = 15000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) { try { const result = await fn(); if (result) return result; } catch {} await sleep(100); }
  throw Error('Browser condition not reached');
}
function call(method, params = {}, sessionId) {
  const id = ++sequence;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pending.delete(id); reject(Error(method + ' timed out')); }, 15000);
    pending.set(id, { resolve: value => { clearTimeout(timer); resolve(value); }, reject });
    socket.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
  });
}
try {
  const port = await waitFor(async () => (await fs.readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0]);
  const version = await (await fetch('http://127.0.0.1:' + port + '/json/version')).json();
  socket = new WebSocket(version.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  socket.onmessage = event => {
    const msg = JSON.parse(event.data);
    if (msg.id && pending.has(msg.id)) {
      const item = pending.get(msg.id); pending.delete(msg.id);
      msg.error ? item.reject(Error(msg.error.message)) : item.resolve(msg.result);
    } else if (msg.method === 'Runtime.exceptionThrown') exceptions.push(msg.params.exceptionDetails);
  };
  const { targetId } = await call('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await call('Target.attachToTarget', { targetId, flatten: true });
  const run = (method, params) => call(method, params, sessionId);
  const evaluate = async expression => (await run('Runtime.evaluate', { expression, returnByValue: true })).result.value;
  await run('Page.enable'); await run('Runtime.enable');
  await run('Page.navigate', { url });
  await waitFor(async () => await evaluate("document.getElementById('updated')?.textContent.includes('更新于')"));
  for (const width of [1440, 768, 390]) {
    await run('Emulation.setDeviceMetricsOverride', { width, height: 1000, deviceScaleFactor: 1, mobile: width < 600 });
    await sleep(150);
    const result = await evaluate("({error:document.getElementById('error').textContent,overflow:document.documentElement.scrollWidth>innerWidth,rows:document.querySelectorAll('[data-task]').length})");
    assert.equal(result.error, ''); assert.equal(result.overflow, false);
    const png = await run('Page.captureScreenshot', { format: 'png' });
    await fs.writeFile(path.join(output, 'panel-' + width + '.png'), Buffer.from(png.data, 'base64'));
    captures.push({ width, ...result });
  }
  if (await evaluate("!!document.querySelector('[data-task]')")) {
    await evaluate("document.querySelector('[data-task]').click()");
    await waitFor(async () => await evaluate("document.querySelector('#detail pre') !== null"));
  }
  assert.deepEqual(exceptions, []);
  await fs.writeFile(path.join(output, 'summary.json'), JSON.stringify({ captures, pageErrors: exceptions }, null, 2));
  console.log(JSON.stringify({ captures, pageErrors: exceptions.length }));
} finally {
  if (socket?.readyState === WebSocket.OPEN) {
    try { await call('Browser.close'); } catch {}
    socket.close();
  }
  await waitFor(() => browser.exitCode !== null, 5000).catch(() => browser.kill());
}
