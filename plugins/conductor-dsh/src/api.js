// Host half of the Web management panel. The panel runs in the browser, so it
// reaches this half over one exact route on the shared, authenticated `/api`
// channel owned by `ctx.connection` — the same pattern the shipped management
// pages use. The route is registered only where that channel is composed; a
// headless composition simply has no panel.
//
// Every method here delegates to ConductorDshService, so the panel, the agent
// tool and `/conductor` cannot drift apart.
import { BridgeError, describeError } from './util.js';

export const API_PATH = '/api/conductor-dsh';
const JSON_HEADERS = { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' };
const json = (payload, status = 200) => new Response(JSON.stringify(payload), { status, headers: JSON_HEADERS });
const failure = (code, message) => ({ ok: false, error: { code, message } });

/** The closed method table. No arbitrary path or shell argument is accepted. */
const METHODS = {
  status: service => service.status(),
  models: (service, params) => params.refresh === true
    ? service.refreshCatalog({ provider_ids: Array.isArray(params.provider_ids) ? params.provider_ids : null,
      allow_provider_network: params.allow_provider_network === true }).then(result => ({ operation: result, catalog: service.models() }))
    : service.models(),
  sessions: service => service.sessions(),
  operate: (service, params) => service.operation({
    request_id: params.request_id, type: params.type, target: params.target,
    expected_revision: params.expected_revision, parameters: params.parameters ?? {},
  }, { actor: 'panel' }),
  operation: (service, params) => service.operationGet(String(params.operation_id ?? '')),
  diagnostics: (service, params) => params.action === 'export'
    ? service.exportDiagnostics(params.project_path ?? null)
    : service.diagnostics.snapshot(),
  reloadCheck: service => service.prepareReload(),
};

/**
 * Register the panel route.
 * @returns a disposer, or `undefined` when the Host has no shared API channel.
 */
export function registerApi({ ctx, service, logger }) {
  const connection = ctx.get('connection');
  if (!connection?.fetch?.register) {
    logger.warn?.('conductor-dsh: the shared /api channel is not composed; the Web panel is unavailable in this Host');
    return undefined;
  }
  const handler = async request => {
    if (request.method !== 'POST') return new Response(null, { status: 405, headers: { allow: 'POST' } });
    let body;
    try { body = await request.json(); }
    catch { return json(failure('invalid_args', 'the request body must be JSON'), 400); }
    if (!body || typeof body !== 'object' || typeof body.method !== 'string') {
      return json(failure('invalid_args', 'the request body must carry a string "method"'), 400);
    }
    const method = METHODS[body.method];
    if (!method) return json(failure('invalid_args', `unknown method "${body.method}"`), 400);
    const params = body.params && typeof body.params === 'object' && !Array.isArray(body.params) ? body.params : {};
    try {
      return json({ ok: true, value: await method(service, params) });
    } catch (error) {
      const code = error?.code ?? 'operation_failed';
      logger.warn?.(`conductor-dsh panel ${body.method}: ${describeError(error)}`);
      // A business failure is never wrapped as a 200 success.
      return json(failure(code, error?.message ?? String(error)), error instanceof BridgeError ? error.status : 500);
    }
  };
  try {
    return connection.fetch.register({ path: API_PATH, methods: ['POST'], requestBody: 'buffered', fetch: handler });
  } catch (error) {
    logger.error?.(`conductor-dsh: registering ${API_PATH} failed: ${describeError(error)}`);
    return undefined;
  }
}
