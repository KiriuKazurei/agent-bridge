// Discovery and heartbeat: how a local Bridge process finds this plugin.
//
// The plugin publishes one descriptor per Conductor project it can see, at
// `<project>/.conductor/dsh/session-browser.json` — the same exchange
// directory the mailbox contract already uses, so a project that runs the
// existing executor needs no new location. The descriptor carries the
// loopback base URL of the DSH web server, the token-authenticated route, the
// capabilities, and the current binding; every heartbeat refreshes
// `updated_at` and `expires_at`.
//
// A descriptor is never used as proof of liveness: the Bridge must observe
// contact inside the stale window, exactly as the Conductor side already
// treats presence.json. On stop, the descriptor is marked `stopping` — the
// final state stays readable, and only this instance's file is touched.
import path from 'node:path';
import { promises as fs } from 'node:fs';
import { PROTOCOL, API_VERSION, PROTOCOL_VERSION, HEARTBEAT_SECONDS, STALE_AFTER_SECONDS,
  DISCOVERY_TTL_SECONDS, CAPABILITIES, writeJsonAtomic, readJson, stringOrNull, nowSec,
  describeError, normalizePath } from './util.js';

const DESCRIPTOR_NAME = 'session-browser.json';

export class Presence {
  constructor({ ctx, identity, binding, logger }) {
    this.ctx = ctx;
    this.identity = identity;
    this.binding = binding;
    this.logger = logger;
    /** @type {Map<string, string>} normalized project root -> as-written root */
    this.roots = new Map();
    this.timer = null;
    this.stopped = false;
  }

  /** The base URL local clients use, or null before the listener is reachable. */
  baseUrl() {
    try {
      return this.ctx.get('webApp')?.getAdvertisedUrl?.() ?? null;
    } catch {
      return null;
    }
  }

  /**
   * Register one project root for descriptor publication. Idempotent; the
   * caller may name the same root in any spelling.
   */
  addRoot(root) {
    const text = stringOrNull(root);
    if (text === null) return false;
    const key = normalizePath(text);
    if (key === null || this.roots.has(key)) return false;
    this.roots.set(key, path.resolve(text));
    return true;
  }

  /**
   * Discover candidate project roots: every registered workspace and every
   * live agent cwd that already carries a `.conductor` directory. Nothing is
   * created; a project that does not exist is simply not published to.
   */
  async discoverRoots() {
    const candidates = new Set();
    const registry = this.ctx.get('workspaceRegistry');
    if (registry?.list) {
      for (const entity of registry.list()) {
        if (stringOrNull(entity.path) !== null) candidates.add(entity.path);
      }
    }
    const store = this.ctx.get('sessions');
    if (store?.list) {
      for (const session of store.list()) {
        const cwd = session?.header?.cwd;
        if (stringOrNull(cwd) !== null) candidates.add(cwd);
      }
    }
    for (const candidate of candidates) {
      let current = path.resolve(candidate);
      while (true) {
        try {
          const stat = await fs.stat(path.join(current, '.conductor'));
          if (stat.isDirectory()) { this.addRoot(current); break; }
        } catch { /* not a project root; keep walking up */ }
        const parent = path.dirname(current);
        if (parent === current) break;
        current = parent;
      }
    }
    return this.roots.size;
  }

  descriptor(root) {
    const base = this.baseUrl();
    return {
      version: 1,
      protocol: PROTOCOL,
      api_version: API_VERSION,
      protocol_version: PROTOCOL_VERSION,
      instance_id: this.identity.instance_id,
      pid: process.pid,
      profile_id: this.identity.profile_id,
      plugin_revision: this.identity.hash,
      base_url: base,
      route: '/api/session-browser',
      panel_route: '/api/session-browser-panel',
      project_id: path.basename(root),
      capabilities: CAPABILITIES,
      bound: this.binding.view(),
      heartbeat_seconds: HEARTBEAT_SECONDS,
      stale_after_seconds: STALE_AFTER_SECONDS,
      updated_at: nowSec(),
      expires_at: nowSec() + DISCOVERY_TTL_SECONDS,
    };
  }

  /** Publish or refresh every descriptor. Returns the number written. */
  async publishAll() {
    const base = this.baseUrl();
    if (base === null) {
      // Without a reachable origin there is nothing a Bridge could call; the
      // absence is reported, never faked as a published descriptor.
      return 0;
    }
    let written = 0;
    for (const root of this.roots.values()) {
      const file = path.join(root, '.conductor', 'dsh', DESCRIPTOR_NAME);
      try {
        await writeJsonAtomic(file, { ...this.descriptor(root), token: this.identity.token });
        written += 1;
      } catch (error) {
        this.logger?.warn?.(`session-browser descriptor ${file}: ${describeError(error)}`);
      }
    }
    return written;
  }

  /** Mark every descriptor this instance published as stopping. */
  async markStopping() {
    for (const root of this.roots.values()) {
      const file = path.join(root, '.conductor', 'dsh', DESCRIPTOR_NAME);
      const current = await readJson(file);
      if (current?.instance_id !== this.identity.instance_id) continue;
      try {
        await writeJsonAtomic(file, { ...current, stopping: true, updated_at: nowSec() });
      } catch (error) {
        this.logger?.warn?.(`session-browser stopping marker ${file}: ${describeError(error)}`);
      }
    }
  }

  /**
   * The binding a previous activation published, read back from the freshest
   * descriptor the plugin can see. A stopping descriptor still names the last
   * binding — the session it names may well exist, and the Bridge is entitled
   * to know what was bound before the plugin went away.
   */
  async previousBinding() {
    let freshest = null;
    for (const root of this.roots.values()) {
      const file = path.join(root, '.conductor', 'dsh', DESCRIPTOR_NAME);
      const current = await readJson(file);
      if (current?.bound && (freshest === null || (current.bound.selected_at ?? 0) > (freshest.selected_at ?? 0))) {
        freshest = current.bound;
      }
    }
    return freshest;
  }

  start() {
    if (this.timer !== null || this.stopped) return;
    this.timer = setInterval(() => {
      void this.discoverRoots().then(() => this.publishAll()).catch(error =>
        this.logger?.warn?.(`session-browser heartbeat: ${describeError(error)}`));
    }, HEARTBEAT_SECONDS * 1000);
    this.timer.unref?.();
  }

  async stop() {
    this.stopped = true;
    if (this.timer !== null) { clearInterval(this.timer); this.timer = null; }
    await this.markStopping();
  }
}
