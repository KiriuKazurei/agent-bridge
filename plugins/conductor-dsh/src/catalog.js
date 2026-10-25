// Model catalog: a redacted, revision-stable view of what this runtime can route
// to. Capability fields are only filled from what the host actually reports; an
// absent value stays null. We never infer a capability from a model's name, and
// we never run a paid inference to prove a model is "online".
import { contentRevision, nowSec, bridgeError, isRecord } from './util.js';

const STALE_GRACE_SECONDS = 0; // expired means expired: saving requires a refresh

export class CatalogCollector {
  constructor({ llm, logger, config, health }) {
    this.llm = llm;
    this.logger = logger;
    this.config = config;
    this.health = health;
    this.snapshot = emptySnapshot();
    this.lastByProvider = new Map();
    this.inFlight = null;
  }

  /**
   * Collect one snapshot. `providers` limits the work to routes the caller
   * cares about; `allowNetwork` overrides the configured default only when it
   * explicitly says the refresh may reach a provider.
   */
  async refresh({ providers = null, allowNetwork = undefined, reason = 'manual' } = {}) {
    if (this.inFlight) return this.inFlight;
    const mayUseNetwork = allowNetwork ?? this.config.catalog.allowProviderNetwork;
    const run = (async () => {
      const listed = await this.#safe(() => this.llm.listProviders(), 'listProviders');
      const all = normalizeProviders(listed.value);
      const targets = providers?.length ? all.filter(item => providers.includes(item.provider_id)) : all;
      if (listed.error) this.health.set('catalog', 'degraded', { stage: 'providers', error: listed.error });
      const results = [];
      for (const provider of targets) {
        const entry = { ...provider, models: [], error: null, collected_at: null };
        if (!mayUseNetwork) {
          entry.error = 'network_not_allowed';
          entry.models = this.lastByProvider.get(provider.provider_id)?.models ?? [];
          entry.complete = false;
        } else {
          const models = await this.#safe(() => this.llm.listModels(provider.provider_id), `listModels(${provider.provider_id})`);
          if (models.error) {
            entry.error = models.error;
            // A failed read keeps the last successful list, marked stale.
            const previous = this.lastByProvider.get(provider.provider_id);
            entry.models = previous?.models ?? [];
            entry.complete = false;
            this.health.set('catalog', 'degraded', { stage: 'provider', provider: provider.provider_id, error: models.error });
          } else {
            entry.models = (models.value ?? []).map(model => normalizeModel(provider.provider_id, model));
            entry.complete = true;
            entry.collected_at = nowSec();
            this.lastByProvider.set(provider.provider_id, { models: entry.models, collected_at: entry.collected_at });
          }
        }
        results.push(entry);
      }
      const providersFailed = results.some(item => !item.complete);
      const next = {
        catalog_revision: contentRevision(results.map(stripVolatile)),
        generated_at: nowSec(),
        expires_at: nowSec() + Math.max(60, this.config.catalog.refreshIntervalSeconds),
        complete: !providersFailed && results.length > 0,
        providers: results,
        refresh_reason: reason,
        allow_provider_network: mayUseNetwork,
      };
      this.snapshot = next;
      this.health.set('catalog', next.complete ? 'ok' : 'degraded', {
        catalog_revision: next.catalog_revision, complete: next.complete, allow_provider_network: mayUseNetwork,
      });
      return next;
    })().finally(() => { this.inFlight = null; });
    this.inFlight = run;
    return run;
  }

  /** Current snapshot; never triggers a provider call. */
  view() {
    const age = nowSec() - (this.snapshot.generated_at ?? 0);
    const expired = !this.snapshot.generated_at || nowSec() >= this.snapshot.expires_at;
    return { ...this.snapshot, age_seconds: this.snapshot.generated_at ? Math.floor(age) : null, stale: expired };
  }

  /**
   * Validate a route the user wants to save. P0 refuses anything the current
   * snapshot does not carry; it never substitutes a "closest" model.
   */
  assertSelectable({ provider, model, reasoning_effort }) {
    const snapshot = this.view();
    if (!snapshot.generated_at) throw bridgeError('capability_unavailable', 'model catalog has not been collected yet', { retryable: true, source: 'plugin' });
    if (snapshot.stale) throw bridgeError('catalog_stale', 'model catalog is expired; refresh it before saving a route', { retryable: true, details: { catalog_revision: snapshot.catalog_revision } });
    const entry = snapshot.providers.find(item => item.provider_id === provider);
    if (!entry) throw bridgeError('route_not_found', `provider ${provider} is not present in the catalog`, { status: 422 });
    const model_entry = entry.models?.find(item => item.model_id === model);
    if (!model_entry) throw bridgeError('route_not_found', `model ${model} is not present in the catalog for ${provider}`, { status: 422 });
    if (model_entry.selectable === false) throw bridgeError('route_not_found', `model ${model} is not selectable`, { status: 422 });
    if (reasoning_effort !== undefined && reasoning_effort !== null) {
      const efforts = model_entry.capabilities?.reasoning_efforts;
      if (efforts === null || efforts === undefined) {
        throw bridgeError('unsupported_option', `reasoning effort for ${provider}/${model} is unknown; omit it or refresh the catalog`, { status: 422 });
      }
      if (!efforts.includes(reasoning_effort)) {
        throw bridgeError('unsupported_option', `${provider}/${model} does not declare effort "${reasoning_effort}"`, { status: 422, details: { declared: efforts } });
      }
    }
    return { catalog_revision: snapshot.catalog_revision, provider, model };
  }

  async #safe(action, label) {
    try { return { value: await action(), error: null }; }
    catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      this.logger?.warn?.(`conductor-dsh catalog ${label}: ${message}`);
      return { value: undefined, error: message };
    }
  }
}

function emptySnapshot() {
  return { catalog_revision: null, generated_at: null, expires_at: null, complete: false, providers: [], refresh_reason: 'none', allow_provider_network: null };
}

function stripVolatile(entry) {
  const { collected_at, ...rest } = entry;
  return rest;
}

function normalizeProviders(list) {
  if (!Array.isArray(list)) return [];
  return list.map(item => {
    if (!isRecord(item)) return null;
    const provider_id = item.id ?? item.provider ?? item.providerId;
    if (typeof provider_id !== 'string' || !provider_id) return null;
    return {
      provider_id,
      display_name: stringOr(item.name ?? item.displayName ?? item.label, provider_id),
      enabled: typeof item.enabled === 'boolean' ? item.enabled : null,
      // A provider we cannot positively confirm is authenticated is 'unknown'.
      auth_state: item.authState === 'ready' || item.auth_state === 'ready' ? 'ready'
        : item.requiresAuth === true || item.auth_state === 'required' ? 'required' : 'unknown',
      source: 'dsh-runtime',
    };
  }).filter(Boolean);
}

function normalizeModel(providerId, model) {
  if (!isRecord(model)) return null;
  const model_id = model.id ?? model.model ?? model.modelId;
  if (typeof model_id !== 'string' || !model_id) return null;
  const efforts = Array.isArray(model.reasoningEfforts) ? model.reasoningEfforts
    : Array.isArray(model.reasoning_efforts) ? model.reasoning_efforts : null;
  const modalities = Array.isArray(model.inputModalities) ? model.inputModalities
    : Array.isArray(model.input_modalities) ? model.input_modalities : null;
  return {
    model_id,
    provider_id: providerId,
    display_name: stringOr(model.name ?? model.displayName ?? model.label, model_id),
    enabled: typeof model.enabled === 'boolean' ? model.enabled : null,
    selectable: typeof model.selectable === 'boolean' ? model.selectable : true,
    capabilities: {
      context_window: numberOrNull(model.contextWindow ?? model.context_window ?? model.maxContextTokens),
      max_output_tokens: numberOrNull(model.maxOutputTokens ?? model.max_output_tokens),
      input_modalities: modalities,
      tools: typeof model.supportsTools === 'boolean' ? model.supportsTools
        : typeof model.tools === 'boolean' ? model.tools : null,
      reasoning_efforts: efforts,
    },
    capability_source: 'dsh-runtime',
    health: { state: 'unknown', failure_class: null, retry_at: null, last_observed_at: null },
  };
}

const stringOr = (value, fallback) => (typeof value === 'string' && value ? value : fallback);
const numberOrNull = value => (Number.isFinite(Number(value)) ? Number(value) : null);
