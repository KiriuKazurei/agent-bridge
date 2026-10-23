// Offline additive installation. DSH owns activation/reload; no process is restarted here.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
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
