// Layered health. The specification forbids collapsing these into one green
// "connected" light: every group answers a different question and is reported
// independently, with the last confirmed fact rather than an inference.
import { nowSec, redact, DROP_KEYS } from './util.js';

export const GROUPS = Object.freeze([
  'installation', 'project_lock', 'native_parent', 'catalog', 'approval', 'control_plane', 'mcp', 'route',
]);

export class Health {
  constructor() {
    this.states = new Map(GROUPS.map(name => [name, { state: 'unknown', detail: null, updated_at: null }]));
    this.events = [];
  }

  set(group, state, detail = null) {
    if (!GROUPS.includes(group)) throw new Error(`unknown health group ${group}`);
    const previous = this.states.get(group);
    const next = { state, detail: redact(detail, { drop: [...DROP_KEYS, 'details'] }), updated_at: nowSec() };
    const changed = previous.state !== state || JSON.stringify(previous.detail) !== JSON.stringify(next.detail);
    if (!changed) return false;
    this.states.set(group, next);
    this.events.push({ group, from: previous.state, to: state, at: next.updated_at });
    if (this.events.length > 200) this.events.splice(0, this.events.length - 200);
    return true;
  }

  get(group) {
    return this.states.get(group) ?? { state: 'unknown', detail: null, updated_at: null };
  }

  /**
   * Every group, always present, even when unknown. `overall` is the worst
   * state, and it is explicitly labelled as a roll-up rather than a fact.
   */
  snapshot() {
    const layers = {};
    for (const group of GROUPS) layers[group] = this.get(group);
    const rank = ['ok', 'degraded', 'blocked', 'failed', 'unknown'];
    const worst = [...new Set(GROUPS.map(group => this.get(group).state))].sort((a, b) => rank.indexOf(b === 'unknown' ? 'degraded' : b) - rank.indexOf(a === 'unknown' ? 'degraded' : a))[0] ?? 'unknown';
    return { layers, rollup: worst, rollup_is_not_a_fact: true };
  }
}
