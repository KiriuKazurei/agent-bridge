// Offline additive installation. DSH owns activation/reload; no process is restarted here.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
const args = process.argv.slice(2);
const option = key => args.find(a => a.startsWith(key + '='))?.slice(key.length + 1);
if (!option('--profile') || !option('--project')) throw Error('Required: --profile=absolute-path --project=absolute-path [--apply]');
const profile = await fs.realpath(option('--profile'));
const project = await fs.realpath(option('--project'));
const source = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../plugins/conductor-dsh');
const target = path.join(profile, 'node_modules', 'conductor-dsh');
const release = path.join(profile, 'plugin-packages', 'conductor-dsh-0.2.0');
const manifestPath = path.join(profile, 'package.json');
const patchPath = path.join(profile, 'cordis.patch.yml');
const text = await fs.readFile(manifestPath, 'utf8');
const patch = await fs.readFile(patchPath, 'utf8');
const manifest = JSON.parse(text);
const bundles = manifest.dsh?.profile?.bundles;
if (!Array.isArray(bundles)) throw Error('Invalid DSH profile bundle selection');
if (args.includes('--upgrade')) {
  if (manifest.dependencies?.['conductor-dsh'] !== 'file:plugin-packages/conductor-dsh-0.2.0' || !bundles.includes('conductor-dsh'))
    throw Error('Upgrade requires the existing offline Conductor 0.2.0 installation');
  for (const folder of [target, release, path.join(target, 'src'), path.join(release, 'src')])
    if ((await fs.lstat(folder)).isSymbolicLink()) throw Error('Refusing redirected plugin directory');
  const marker = /# BEGIN conductor-dsh activation[\s\S]*?# END conductor-dsh activation/;
  const activation = patch.match(marker)?.[0];
  if (!activation || !activation.includes('id: conductor-dsh')) throw Error('Owned activation block not found');
  const configured = activation.match(/^\s*project:\s*(.+)$/m)?.[1]?.trim();
  const configuredPath = configured?.startsWith('"') ? JSON.parse(configured)
    : configured?.startsWith("'") ? configured.slice(1, -1).replaceAll("''", "'") : configured;
  if (!configuredPath || await fs.realpath(configuredPath) !== project) throw Error('Upgrade project must match the existing activation');
  // Do not unload a plugin while it owns an unresolved execution.
  const projects = new Set([project]);
  for (const arg of args.filter(a => a.startsWith('--check-project='))) projects.add(await fs.realpath(arg.slice('--check-project='.length)));
  try {
    const presence = JSON.parse(await fs.readFile(path.join(project, '.conductor/dsh/presence.json'), 'utf8'));
    for (const item of presence.projects || []) projects.add(await fs.realpath(item));
  } catch (error) { if (error.code !== 'ENOENT') throw error; }
  for (const checked of projects) {
  const mailbox = path.join(checked, '.conductor', 'dsh');
  let entries = [];
  try { entries = await fs.readdir(mailbox); }
  catch (error) { if (error.code !== 'ENOENT') throw error; }
  for (const file of entries) {
    if (file.endsWith('.request.json')) throw Error('Queued attempt retained; upgrade deferred');
    if (file.endsWith('.state.json')) {
      const state = JSON.parse(await fs.readFile(path.join(mailbox, file), 'utf8'));
      if (!['completed', 'failed', 'cancelled'].includes(state.status) || state.drained === false) throw Error('Unresolved attempt retained; upgrade deferred');
    }
    if (file.endsWith('.running.json')) {
      const stateFile = file.slice(0, -'.running.json'.length) + '.state.json';
      const state = JSON.parse(await fs.readFile(path.join(mailbox, stateFile), 'utf8'));
      if (!['completed', 'failed', 'cancelled'].includes(state.status) || state.drained === false) throw Error('Unresolved claimed attempt retained; upgrade deferred');
    }
  }
  }
  const backup = path.join(profile, '.plugin-manager', 'conductor-backups', new Date().toISOString().replaceAll(':', '-'));
  const files = ['src/index.js', 'README.md', 'approval-client.mjs'];
  const missing = new Set();
  const updatedActivation = activation.replace(/^\s*autoDiscover:.*\r?\n/gm, '')
    .replace(/(    maxActive:.*)/, '$1\n    autoDiscover: true');
  if (!updatedActivation.includes('    autoDiscover: true')) throw Error('Unsupported activation configuration');
  for (const file of files) {
    if (file === 'approval-client.mjs') {
      const present = await Promise.all([target, release].map(folder => fs.access(path.join(folder, file))
        .then(() => true, error => { if (error.code === 'ENOENT') return false; throw error; })));
      if (present.every(value => !value)) { missing.add(file); continue; } // Older installations had no optional client.
    }
    const installed = await fs.readFile(path.join(target, file));
    if (Buffer.compare(installed, await fs.readFile(path.join(release, file))) !== 0) {
      const expected = option('--expected-runtime-sha256');
      if (file !== 'src/index.js' || !expected || createHash('sha256').update(installed).digest('hex') !== expected.toLowerCase())
        throw Error('Installed runtime/release differ; review and provide the exact --expected-runtime-sha256 before reconciliation');
    }
  }
  console.log(JSON.stringify({ profile, project, target, release, backup, upgrade: true,
    autoDiscover: true, checkedProjects: [...projects], apply: args.includes('--apply'), restart: 'not performed' }));
  if (!args.includes('--apply')) process.exit(0);
  await fs.mkdir(backup, { recursive: true });
  await fs.writeFile(path.join(backup, 'cordis.patch.yml'), patch, { flag: 'wx' });
  for (const [name, folder] of [['runtime', target], ['release', release]]) {
    for (const file of files) {
      const destination = path.join(backup, name, file);
      await fs.mkdir(path.dirname(destination), { recursive: true });
      if (!missing.has(file)) await fs.copyFile(path.join(folder, file), destination, fs.constants.COPYFILE_EXCL);
      const temporary = path.join(folder, file + '.conductor.new');
      await fs.copyFile(path.join(source, file), temporary, fs.constants.COPYFILE_EXCL);
      await fs.rename(temporary, path.join(folder, file));
    }
  }
  await fs.writeFile(patchPath + '.conductor.new', patch.replace(marker, updatedActivation), { flag: 'wx' });
  await fs.rename(patchPath + '.conductor.new', patchPath);
  await fs.writeFile(path.join(backup, 'receipt.json'), JSON.stringify({ source, target, release, checkedProjects: [...projects],
    expectedRuntimeSha256: option('--expected-runtime-sha256'), sourceRevision: createHash('sha256').update(await fs.readFile(path.join(source, 'src/index.js'))).digest('hex') }, null, 2));
  process.exit(0);
}
try { await fs.lstat(target); throw Error('Existing installation retained; reconcile it before reinstalling'); }
catch (e) { if (e.code !== 'ENOENT') throw e; }
try { await fs.lstat(release); throw Error('Existing release retained'); }
catch (e) { if (e.code !== 'ENOENT') throw e; }
// Reject package-level redirects. The chosen profile itself may be a deliberate relocation.
for (const folder of ['node_modules', 'plugin-packages', '.plugin-manager']) {
  try {
    if ((await fs.lstat(path.join(profile, folder))).isSymbolicLink()) throw Error('Refusing redirected ' + folder);
  } catch (e) { if (e.code !== 'ENOENT') throw e; }
}
if (manifest.dependencies?.['conductor-dsh'] || bundles.includes('conductor-dsh')) throw Error('Existing profile entry retained');
if (/\bid:\s*['"]?conductor-dsh\b/.test(patch)) throw Error('Existing plugin override retained');
const backup = path.join(profile, '.plugin-manager', 'conductor-backups', new Date().toISOString().replaceAll(':', '-'));
console.log(JSON.stringify({ profile, project, target, release, backup, apply: args.includes('--apply'), restart: 'not performed' }));
if (!args.includes('--apply')) process.exit(0);
await fs.mkdir(backup, { recursive: true });
await fs.writeFile(path.join(backup, 'package.json'), text, { flag: 'wx' });
await fs.writeFile(path.join(backup, 'cordis.patch.yml'), patch, { flag: 'wx' });
await fs.mkdir(target);
try {
  await fs.mkdir(release, { recursive: true });
  for (const name of ['package.json', 'README.md', 'src', 'cordis.patch.yml', 'approval-client.mjs']) {
    await fs.cp(path.join(source, name), path.join(release, name), { recursive: true, errorOnExist: true, force: false });
    await fs.cp(path.join(release, name), path.join(target, name), { recursive: true, errorOnExist: true, force: false });
  }
  manifest.dependencies ??= {};
  manifest.dependencies['conductor-dsh'] = 'file:plugin-packages/conductor-dsh-0.2.0';
  bundles.push('conductor-dsh');
  const updatedPatch = patch.trimEnd() + '\n\n# BEGIN conductor-dsh activation\n- id: conductor-dsh\n  disabled: false\n  config:\n    project: ' + JSON.stringify(project) + '\n    maxActive: 4\n# END conductor-dsh activation\n';
  await fs.writeFile(patchPath + '.conductor.new', updatedPatch, { flag: 'wx' });
  await fs.rename(patchPath + '.conductor.new', patchPath);
  await fs.writeFile(manifestPath + '.conductor.new', JSON.stringify(manifest, null, 2) + '\n', { flag: 'wx' });
  await fs.rename(manifestPath + '.conductor.new', manifestPath);
  await fs.writeFile(path.join(backup, 'receipt.json'), JSON.stringify({ target, release, source, project, installedAt: new Date().toISOString() }, null, 2));
} catch (error) {
  // A partial package is retained as evidence; no recursive deletion or foreign rollback.
  throw Error('Installation failed; original manifest backup is at ' + backup, { cause: error });
}
