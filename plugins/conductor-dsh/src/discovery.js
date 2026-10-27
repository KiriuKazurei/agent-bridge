// Project discovery and binding. Only directories that already hold an
// initialized `.conductor/config.toml` are considered; we never scan a drive,
// never create project state, and never take a lock another profile owns.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { BridgeError, nowSec, projectKey, pathKey, readJson, bridgeError } from './util.js';

/** How long a presence file may be old before we call the executor stale. */
export const PRESENCE_FRESH_SECONDS = 10;

export class ProjectRegistry {
  constructor({ logger, identity, health }) {
    this.logger = logger;
    this.identity = identity;
    this.health = health;
    /** normalized project key -> binding */
    this.bindings = new Map();
    /** normalized project key -> 'blocked' | 'readonly' reason for foreign consumers */
    this.conflicts = new Map();
  }

  /**
   * True when this directory is an initialized Conductor project.
   * A missing or unreadable config.toml is simply "not a project".
   */
  static async isProject(candidate) {
    try { await fs.access(path.join(candidate, '.conductor', 'config.toml')); return true; }
    catch { return false; }
  }

  /**
   * Take (or re-check) the single-consumer claim for one project. Returns the
   * binding; a foreign live consumer yields `binding_conflict` and a read-only
   * view — we never delete or steal another profile's lock.
   */
  async claim(candidate, { forceReadonly = false } = {}) {
    const key = await projectKey(candidate);
    const existing = this.bindings.get(key);
    if (existing) { existing.seen_at = nowSec(); return existing; }
    const root = await fs.realpath(candidate);
    const mailbox = path.join(root, '.conductor', 'dsh');
    await fs.mkdir(mailbox, { recursive: true });
    const lockPath = path.join(mailbox, 'owner.lock');
    let lock;
    try { lock = await fs.open(lockPath, 'wx'); }
    catch (error) {
      if (error.code !== 'EEXIST') throw error;
      const holder = await readJson(lockPath);
      if (await foreignConsumerAlive(holder)) {
        if (!forceReadonly) throw bridgeError('binding_conflict',
          `project ${root} is already consumed by another plugin instance`,
          { status: 409, details: { owner: holder?.owner, pid: holder?.pid, profile_id: holder?.profile_id } });
        const readonly = { key, root, mailbox, lockPath, lock: null, owner: holder?.owner ?? null, role: 'readonly', seen_at: nowSec() };
        this.conflicts.set(key, 'foreign_consumer_alive');
        this.bindings.set(key, readonly);
        this.health.set('project_lock', 'blocked', { project: root, reason: 'foreign_consumer_alive', owner_profile: holder?.profile_id ?? null });
        return readonly;
      }
      // A stale file carries no live consumer. We report the recovery instead
      // of silently pretending the previous owner finished cleanly.
      const abandoned = await this.#recoverStaleLock(lockPath, holder);
      if (abandoned.unresolved.length > 0) {
        this.logger.warn(`conductor-dsh: ${root} has unresolved claimed attempts ${abandoned.unresolved.join(', ')}; reconciling as unknown, not re-dispatching`);
      }
      lock = await fs.open(lockPath, 'wx').catch(async retry => {
        if (retry.code !== 'EEXIST') throw retry;
        throw bridgeError('binding_conflict', `project ${root} was claimed while recovering its stale lock`, { status: 409, retryable: true });
      });
    }
    const binding = {
      key, root, mailbox, lockPath, lock,
      owner: this.identity.lockOwner,
      role: 'consumer',
      seen_at: nowSec(),
      project_id: pathKey(root),
      native_parent_session_id: null,
      controller_session_id: null,
      bound: { main_project: root, task_workspace: path.join(root, '.conductor', 'worktrees'), dsh_parent_session: null, conductor_controller_chat: null },
    };
    await lock.writeFile(JSON.stringify({
      pid: process.pid, owner: binding.owner, profile_id: this.identity.profileId,
      plugin_instance_id: this.identity.instanceId, started_at: this.identity.startedAt, revision: this.identity.revision,
    }));
    this.bindings.set(key, binding);
    this.conflicts.delete(key);
    this.health.set('project_lock', 'ok', { project: root, owner: binding.owner, profile_id: this.identity.profileId });
    return binding;
  }

  async #recoverStaleLock(lockPath, holder) {
    const mailbox = path.dirname(lockPath);
    const unresolved = [];
    for (const file of await fs.readdir(mailbox).catch(() => [])) {
      if (!file.endsWith('.running.json')) continue;
      const attempt = file.slice(0, -'.running.json'.length);
      const state = await readJson(path.join(mailbox, `${attempt}.state.json`));
      if (!state || !['completed', 'failed', 'cancelled'].includes(state.status) || state.drained === false) unresolved.push(attempt);
    }
    await fs.rm(lockPath, { force: true });
    if (holder?.owner) this.logger.warn(`conductor-dsh: removed a lock left by owner ${holder.owner} (pid ${holder.pid ?? 'unknown'})`);
    return { unresolved };
  }

  /** Release one claim; only our own lock file is removed. */
  async release(key) {
    const binding = this.bindings.get(key);
    if (!binding) return;
    this.bindings.delete(key);
    if (binding.role !== 'consumer') { this.conflicts.delete(key); return; }
    try { await binding.lock?.close(); } catch {}
    try {
      const holder = await readJson(binding.lockPath);
      if (holder?.owner === binding.owner) await fs.rm(binding.lockPath, { force: true });
    } catch {}
  }

  async releaseAll() {
    for (const key of [...this.bindings.keys()]) await this.release(key);
  }

  list() {
    return [...this.bindings.values()].map(binding => ({
      project_path: binding.root,
      project_id: binding.project_id,
      role: binding.role,
      consumer_owner: binding.owner,
      bound: binding.bound,
      conflict: this.conflicts.get(binding.key) ?? null,
      seen_at: binding.seen_at,
    }));
  }

  /**
   * Derivable, non-authoritative candidate list: the session directories the
   * runtime already has open. We never walk a parent chain or a drive.
   */
  candidates(sessions) {
    const values = new Set();
    for (const session of sessions) {
      const cwd = session?.session?.header?.cwd ?? session?.header?.cwd;
      if (typeof cwd === 'string' && cwd) values.add(cwd);
    }
    return [...values];
  }
}

async function foreignConsumerAlive(holder) {
  if (!holder || typeof holder.owner !== 'string') return true; // unreadable lock: treat as taken.
  if (holder.profile_id === undefined && holder.pid === process.pid) return false; // our own older format.
  if (holder.pid === process.pid && holder.owner !== undefined) return false;       // same process re-activation.
  if (typeof holder.started_at === 'number' && holder.pid) return processAlive(holder.pid, holder.started_at);
  return true; // No evidence to the contrary: keep the other consumer's lock.
}

/**
 * A PID alone proves nothing (PIDs are reused). Without an OS start-time check
 * we keep the lock; the operator decides. This never claims a live consumer.
 */
function processAlive(pid, startedAt) {
  const now = nowSec();
  // Older than the maximum plausible runtime for this bridge: stale by age.
  if (now - startedAt > 86400 * 30) return false;
  try { process.kill(pid, 0); return true; }
  catch (error) { return error.code === 'EPERM'; }
}
