// The Bridge-facing surface: one closed method table served over two
// transports.
//
//   * `/api/session-browser` — an exact route on the DSH web server, guarded
//     by a per-activation bearer token that only the discovery file carries.
//     This is the transport a local Bridge process uses.
//   * `/api/session-browser-panel` — a route on the shared, browser-
//     authenticated `/api` channel, used by the plugin's own panel.
//
// Both transports answer the same methods with the same envelope
// (`{ok:true,value}` / `{ok:false,error}`); a business failure is never
// wrapped as a 200 success. The panel transport additionally requires the
// browser session (or the bridge token), so a token-less local process cannot
// reach it either.
import { randomUUID } from 'node:crypto';
import { BRIDGE_ROUTE, PANEL_ROUTE, PROTOCOL, API_VERSION, PROTOCOL_VERSION, CAPABILITIES,
  HEARTBEAT_SECONDS, STALE_AFTER_SECONDS, BridgeError, describeError, stringOrNull, nowSec,
  exchangeDirFor, projectRootFor } from './util.js';

/** One activation's identity: stable profile, per-activation instance and token. */
export function createIdentity(revision) {
  return {
    instance_id: `sb-${randomUUID()}`,
    token: randomUUID(),
    profile_id: revision.profile_id,
    hash: revision.hash,
  };
}

const STATUS_OF = error => (error instanceof BridgeError ? error.status : 500);

export class BridgeService {
  constructor({ ctx, identity, catalog, binding, dispatcher, presence, logger }) {
    this.ctx = ctx;
    this.identity = identity;
    this.catalog = catalog;
    this.binding = binding;
    this.dispatcher = dispatcher;
    this.presence = presence;
    this.logger = logger;
    /** Cached snapshot for row lookups; refreshed at most once per second. */
    this.cache = { at: 0, value: null };
  }

  /** The closed method table. No arbitrary path, filter or command is accepted. */
  get methods() {
    return {
      hello: () => this.hello(),
      sessions: () => this.sessions(),
      select: params => this.select(params),
      unselect: () => this.unselect(),
      dispatch: params => this.dispatch(params),
      attempts: () => this.attempts(),
      cancel: params => this.cancel(params),
      status: () => this.status(),
      catalog: () => this.catalogModels(),
    };
  }

  async hello() {
    const base = this.presence.baseUrl();
    return {
      protocol: PROTOCOL,
      api_version: API_VERSION,
      protocol_version: PROTOCOL_VERSION,
      profile_id: this.identity.profile_id,
      plugin_instance_id: this.identity.instance_id,
      plugin_revision: this.identity.hash,
      base_url: base,
      route: BRIDGE_ROUTE,
      capabilities: CAPABILITIES,
      heartbeat_seconds: HEARTBEAT_SECONDS,
      stale_after_seconds: STALE_AFTER_SECONDS,
      bound: this.binding.view(),
      server_time: nowSec(),
    };
  }

  async sessions() {
    return await this.catalog.snapshot();
  }

  /** One snapshot row, from a at-most-one-second-old cache. */
  async rowOf(sessionId) {
    const now = Date.now();
    if (this.cache.value === null || now - this.cache.at > 1000) {
      this.cache = { at: now, value: await this.catalog.snapshot() };
    }
    return this.cache.value.sessions.find(row => row.session_id === sessionId) ?? null;
  }

  async select(params) {
    const sessionId = stringOrNull(params?.session_id);
    if (sessionId === null) {
      throw new BridgeError('invalid_args', 'select needs a session_id', { status: 400 });
    }
    const row = await this.rowOf(sessionId);
    if (row === null) {
      throw new BridgeError('session_not_found', `session ${sessionId} is not visible to this Host`,
        { status: 404 });
    }
    const bound = this.binding.select(row, {
      provider: params?.provider,
      model: params?.model,
      reasoning_effort: params?.reasoning_effort,
    });
    if (stringOrNull(params?.project_path) !== null) this.presence.addRoot(params.project_path);
    await this.presence.publishAll();
    return { ok: true, bound: this.binding.view(), session: row };
  }

  async unselect() {
    const previous = this.binding.unselect();
    await this.presence.publishAll();
    return { ok: true, previous: previous === null ? null : this.binding.view() };
  }

  async dispatch(params) {
    const view = await this.dispatcher.admit(params, {
      exchangeDirFor: this.#exchangeDirFor,
      projectRootFor: this.#projectRootFor,
    });
    return view;
  }

  async attempts() {
    return { attempts: this.dispatcher.list(), bound: this.binding.view() };
  }

  async cancel(params) {
    const attemptId = stringOrNull(params?.attempt_id);
    if (attemptId === null) {
      throw new BridgeError('invalid_args', 'cancel needs an attempt_id', { status: 400 });
    }
    return await this.dispatcher.cancel(attemptId);
  }

  async status() {
    const sessions = await this.catalog.snapshot();
    const attempts = this.dispatcher.list();
    const bound = this.binding.view();
    const controller = this.ctx.get('sessionController');
    return {
      installation: {
        plugin_revision: this.identity.hash,
        profile_id: this.identity.profile_id,
        plugin_instance_id: this.identity.instance_id,
        protocol: PROTOCOL,
        api_version: API_VERSION,
        capabilities: CAPABILITIES,
        session_controller: controller?.prompt ? true : false,
        web_origin: this.presence.baseUrl(),
      },
      binding: bound === null
        ? { state: 'disabled', reason: 'no bridge session is bound' }
        : { state: bound.recovered ? 'recovered' : 'ok', ...bound },
      sessions: {
        total: sessions.sessions.length,
        bindable: sessions.sessions.filter(row => row.bindable).length,
        workspaces: sessions.workspaces.length,
        revision: sessions.revision,
      },
      dispatch: {
        tracked: attempts.length,
        active: attempts.filter(attempt => !['completed', 'failed', 'cancelled', 'unknown'].includes(attempt.status)).length,
        by_status: attempts.reduce((accumulator, attempt) => {
          accumulator[attempt.status] = (accumulator[attempt.status] ?? 0) + 1;
          return accumulator;
        }, {}),
      },
      presence: {
        roots: this.presence.roots.size,
        heartbeat_seconds: HEARTBEAT_SECONDS,
        stale_after_seconds: STALE_AFTER_SECONDS,
      },
    };
  }

  async catalogModels() {
    const controller = this.ctx.get('sessionController');
    if (!controller?.modelCatalog) {
      throw new BridgeError('capability_unavailable', 'the model catalog is unavailable in this Host', { status: 503 });
    }
    return await controller.modelCatalog();
  }

  // The dispatcher resolves the exchange directory through these closures so
  // the path rules stay in util.js, shared with the presence module.
  #exchangeDirFor = root => exchangeDirFor(root);
  #projectRootFor = cwd => projectRootFor(cwd);
}

// ------------------------------------------------------------------ transports

/** Register the token-guarded Bridge route on the DSH web server. */
export function registerBridgeRoute(ctx, service, identity) {
  return ctx.inject(['webServer'], inner => {
    const server = inner.get('webServer');
    if (!server?.register) {
      inner.logger?.warn?.('session-browser: the web server is not composed; the Bridge route is unavailable');
      return undefined;
    }
    try {
      return server.register({
        kind: 'exact',
        path: BRIDGE_ROUTE,
        handler: async (req, res) => handleNodeRequest(service, identity, req, res, 'bridge'),
      });
    } catch (error) {
      inner.logger?.error?.(`session-browser: registering ${BRIDGE_ROUTE} failed: ${describeError(error)}`);
      return undefined;
    }
  });
}

/** Register the panel route on the shared, browser-authenticated `/api` channel. */
export function registerPanelRoute(ctx, service, identity) {
  return ctx.inject(['connection'], inner => {
    const connection = inner.get('connection');
    if (!connection?.fetch?.register) {
      inner.logger?.warn?.('session-browser: the shared /api channel is not composed; the panel route is unavailable');
      return undefined;
    }
    try {
      return connection.fetch.register({
        path: PANEL_ROUTE,
        methods: ['POST'],
        requestBody: 'buffered',
        fetch: async request => handleFetchRequest(service, identity, request, 'panel'),
      });
    } catch (error) {
      inner.logger?.error?.(`session-browser: registering ${PANEL_ROUTE} failed: ${describeError(error)}`);
      return undefined;
    }
  });
}

const MAX_BODY_BYTES = 1024 * 1024;

/** Shared authorization: the Bridge token, or a browser session on the panel route. */
function authorized(identity, headers, transport) {
  const header = headers.get?.('authorization') ?? headers.authorization ?? null;
  if (typeof header === 'string' && header.startsWith('Bearer ')) {
    return header.slice(7) === identity.token;
  }
  if (transport === 'bridge') return false;
  // The panel route runs on the shared `/api` channel, which authenticates the
  // browser session itself; a caller that presents neither the channel session
  // nor the bridge token is refused here as well.
  const cookie = headers.get?.('cookie') ?? headers.cookie ?? null;
  return typeof cookie === 'string' && cookie.length > 0;
}

/** A cross-origin browser write is never a Bridge call. */
function crossOrigin(headers) {
  const origin = headers.get?.('origin') ?? headers.origin ?? null;
  return typeof origin === 'string' && origin.length > 0;
}

async function readFetchBody(request, limit = MAX_BODY_BYTES) {
  const text = await request.text();
  if (text.length > limit) {
    throw new BridgeError('invalid_args', `the request body exceeds ${limit} bytes`, { status: 413 });
  }
  return text;
}

async function readNodeBody(req, limit = MAX_BODY_BYTES) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > limit) throw new BridgeError('invalid_args', `the request body exceeds ${limit} bytes`, { status: 413 });
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString('utf8');
}

/** The method table dispatch, shared by both transports. */
async function dispatch(service, method, params) {
  const table = service.methods;
  const entry = table[method];
  if (typeof entry !== 'function') {
    throw new BridgeError('invalid_args', `unknown method "${method}"`, { status: 400 });
  }
  return await entry(params ?? {});
}

const json = (payload, status) => new Response(JSON.stringify(payload), {
  status,
  headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
});

const failure = (error, requestId = null) => ({
  ok: false,
  request_id: requestId,
  error: {
    code: error?.code ?? 'operation_failed',
    message: error?.message ?? String(error),
    retryable: error?.retryable === true,
    details: error?.details ?? null,
  },
});

async function handleFetchRequest(service, identity, request, transport) {
  if (request.method !== 'POST') {
    return new Response(null, { status: 405, headers: { allow: 'POST' } });
  }
  if (crossOrigin(request.headers)) {
    return json(failure(new BridgeError('unauthorized', 'cross-origin writes are refused', { status: 403 })), 403);
  }
  if (!authorized(identity, request.headers, transport)) {
    return json(failure(new BridgeError('unauthorized', 'a valid session or bridge token is required', { status: 403 })), 403);
  }
  let body;
  try {
    const text = await readFetchBody(request);
    body = text.length === 0 ? {} : JSON.parse(text);
  } catch (error) {
    const wrapped = error instanceof BridgeError ? error
      : new BridgeError('invalid_args', 'the request body must be JSON', { status: 400 });
    return json(failure(wrapped), STATUS_OF(wrapped));
  }
  if (!body || typeof body !== 'object' || typeof body.method !== 'string') {
    return json(failure(new BridgeError('invalid_args', 'the request body must carry a string "method"', { status: 400 })), 400);
  }
  try {
    const value = await dispatch(service, body.method, body.params);
    return json({ ok: true, value });
  } catch (error) {
    const wrapped = error instanceof BridgeError ? error
      : new BridgeError('operation_failed', describeError(error));
    return json(failure(wrapped, body.request_id ?? null), STATUS_OF(wrapped));
  }
}

async function handleNodeRequest(service, identity, req, res, transport) {
  const send = (payload, status) => {
    const text = JSON.stringify(payload);
    res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
    res.end(text);
  };
  if (req.method !== 'POST') {
    res.writeHead(405, { allow: 'POST' });
    res.end();
    return;
  }
  const headers = new Headers(Object.entries(req.headers)
    .map(([key, value]) => [key, Array.isArray(value) ? value.join(', ') : String(value)]));
  if (crossOrigin(headers)) {
    send(failure(new BridgeError('unauthorized', 'cross-origin writes are refused', { status: 403 })), 403);
    return;
  }
  if (!authorized(identity, headers, transport)) {
    send(failure(new BridgeError('unauthorized', 'a valid bridge token is required', { status: 403 })), 403);
    return;
  }
  let body;
  try {
    const text = await readNodeBody(req);
    body = text.length === 0 ? {} : JSON.parse(text);
  } catch (error) {
    const wrapped = error instanceof BridgeError ? error
      : new BridgeError('invalid_args', 'the request body must be JSON', { status: 400 });
    send(failure(wrapped), STATUS_OF(wrapped));
    return;
  }
  if (!body || typeof body !== 'object' || typeof body.method !== 'string') {
    send(failure(new BridgeError('invalid_args', 'the request body must carry a string "method"', { status: 400 })), 400);
    return;
  }
  try {
    const value = await dispatch(service, body.method, body.params);
    send({ ok: true, value }, 200);
  } catch (error) {
    const wrapped = error instanceof BridgeError ? error
      : new BridgeError('operation_failed', describeError(error));
    send(failure(wrapped, body.request_id ?? null), STATUS_OF(wrapped));
  }
}
