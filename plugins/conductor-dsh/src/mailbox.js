// Mailbox: the file protocol Conductor and this plugin already share. One
// attempt is claimed exactly once (request -> running rename), facts are
// published to `.state.json`, cancellation is a file signal, and the heartbeat
// is `presence.json`. Terminal facts are only published after the native handle
// has drained; without that evidence the attempt stays `unknown`.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { BridgeError, atomicWrite, nowSec, readJson, bridgeError } from './util.js';

export const STATE_VERSION = 1;
export const TERMINAL = ['completed', 'failed', 'cancelled'];

export class Mailbox {
  constructor({ binding, identity, budget, logger }) {
    this.binding = binding;
    this.identity = identity;
    this.budget = budget;
    this.logger = logger;
    this.root = binding.mailbox;
    this.writes = new Map();
  }

  get owner() { return this.binding.owner; }

  /** Atomic publish of one state document, serialized per attempt. */
  report(attempt, status, extra = {}) {
    const next = (this.writes.get(attempt) ?? Promise.resolve())
      .catch(() => {})
      .then(() => atomicWrite(path.join(this.root, `${attempt}.state.json`), {
        attempt_id: attempt,
        status,
        owner: this.owner,
        plugin_revision: this.identity.revision,
        profile_id: this.identity.profileId,
        plugin_instance_id: this.identity.instanceId,
        drained: false,
        updated_at: nowSec(),
        ...extra,
      }, this.owner));
    this.writes.set(attempt, next);
    return next;
  }

  async state(attempt) { return readJson(path.join(this.root, `${attempt}.state.json`)); }
  async hasCancel(attempt) { return fs.access(path.join(this.root, `${attempt}.cancel`)).then(() => true, () => false); }
  async entries() { return fs.readdir(this.root).catch(() => []); }

  /**
   * Claim one request. The rename is the claim: a lost race means another
   * consumer owns it, and we never read a request we did not claim.
   */
  async claim(attempt) {
    const source = path.join(this.root, `${attempt}.request.json`);
    const claimed = path.join(this.root, `${attempt}.running.json`);
    this.budget.count++;
    try { await fs.rename(source, claimed); }
    catch (error) { this.budget.count--; throw error; }
    const request = await readJson(claimed);
    if (!request || request.version !== 1 || request.attempt_id !== attempt) {
      throw bridgeError('invalid_args', 'mailbox identity mismatch', { status: 400, details: { attempt } });
    }
    return request;
  }

  /** Read a claimed request without claiming it (recovery of a running file). */
  async readClaimed(attempt) { return readJson(path.join(this.root, `${attempt}.running.json`)); }

  async releaseSlot() { this.budget.count = Math.max(0, this.budget.count - 1); }

  /**
   * presence.json: heartbeat, visible sessions, route cooldowns, the projects
   * this instance consumes, and what it can actually do. Freshness threshold on
   * the Conductor side is 10 seconds.
   */
  async publishPresence({ sessions, capabilities, projects, routeHealth, controlState }) {
    if (this.binding.role !== 'consumer') return;
    await atomicWrite(path.join(this.root, 'presence.json'), {
      version: 1,
      owner: this.binding.owner,
      profile_id: this.identity.profileId,
      plugin_instance_id: this.identity.instanceId,
      updated_at: nowSec(),
      sessions,
      plugin_revision: this.identity.revision,
      cooldowns: [...this.budget.cooldowns.values()].map(({ provider, model, retry_at }) => ({ provider, model, retry_at })),
      route_health: routeHealth,
      projects,
      control_plane: controlState,
      capabilities,
    }, this.binding.owner);
  }

  async clearPresence() {
    if (this.binding.role !== 'consumer') return;
    await atomicWrite(path.join(this.root, 'presence.json'), {
      version: 1, owner: this.binding.owner, profile_id: this.identity.profileId,
      updated_at: 0, sessions: [], stopping: true,
    }, this.binding.owner).catch(() => {});
  }

  /** Every attempt that is not provably finished, for reload/upgrade checks. */
  async unresolved() {
    const out = { active: [], unknown: [], pending_approval: [], queued: [] };
    for (const file of await this.entries()) {
      if (file.endsWith('.request.json')) { out.queued.push(file.slice(0, -'.request.json'.length)); continue; }
      if (!file.endsWith('.state.json')) continue;
      const state = await readJson(path.join(this.root, file));
      if (!state) continue;
      if (!TERMINAL.includes(state.status) || state.drained === false) {
        (state.status === 'unknown' ? out.unknown : out.active).push(state.attempt_id);
      }
      if (Array.isArray(state.pending_approval_ids) && state.pending_approval_ids.length > 0) out.pending_approval.push(state.attempt_id);
    }
    return out;
  }
}

/** Route cooldown store shared by every project in this activation. */
export class Budget {
  constructor(maxActive) {
    this.maxActive = Math.max(1, Math.min(32, maxActive));
    this.count = 0;
    this.cooldowns = new Map();
    this.projects = new Set();
  }
  static routeKey(provider, model) { return JSON.stringify([provider, model]); }
  remember({ provider, model, retry_at }) {
    if (!provider || !model || !(retry_at > nowSec())) return;
    const key = Budget.routeKey(provider, model);
    const old = this.cooldowns.get(key);
    if (!old || old.retry_at < retry_at) this.cooldowns.set(key, { provider, model, retry_at });
  }
  cooling(provider, model) {
    const item = this.cooldowns.get(Budget.routeKey(provider, model));
    return item && item.retry_at > nowSec() ? item : undefined;
  }
  prune() { for (const [key, item] of this.cooldowns) if (item.retry_at <= nowSec()) this.cooldowns.delete(key); }
  get available() { return this.count < this.maxActive; }

  /** Health view: per-route cooldown with the reason, never a global "busy". */
  health() {
    return [...this.cooldowns.values()].map(({ provider, model, retry_at }) => ({
      provider, model, retry_at, seconds_remaining: Math.max(0, Math.ceil(retry_at - nowSec())),
    }));
  }
}
