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
   * cares about; `allowNetwork` permits provider-reaching discovery.
   *
   * `llm.listModels()` reads the runtime's already-loaded adapter directory
   * (local profile configuration) — it is not a paid inference and is not the
   * "probe the account by calling the model" path the specification forbids, so
   * it always runs. `allowNetwork` gates only `llm.discoverModels()`, which does
   * reach the provider.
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
        const models = await this.#safe(() => this.llm.listModels(provider.provider_id), `listModels(${provider.provider_id})`);
        if (models.error) {
          entry.error = models.error;
          // A failed read keeps the last successful list, marked stale.
          const previous = this.lastByProvider.get(provider.provider_id);
          entry.models = previous?.models ?? [];
          entry.complete = false;
          this.health.set('catalog', 'degraded', { stage: 'provider', provider: provider.provider_id, error: models.error });
        } else {
          const listedModels = models.value ?? [];
          const enriched = [];
          for (const model of listedModels) {
            const base = normalizeModel(provider.provider_id, model);
            if (!base) continue;
            // `listModels()` intentionally carries only identity and modalities.
            // Context window, output ceiling and reasoning efforts come from
            // `resolveModelInfo()`, which is an adapter-local metadata lookup —
            // it is not a model call and cannot prove the route is healthy.
            const info = await this.#safe(
              () => this.llm.resolveModelInfo(provider.provider_id, base.model_id),
              `resolveModelInfo(${provider.provider_id}/${base.model_id})`);
            if (info.value) applyModelInfo(base, info.value);
            else base.capabilities.unresolved = 'resolve_model_info_failed';
            enriched.push(base);
          }
          entry.models = enriched;
          entry.complete = true;
          entry.collected_at = nowSec();
          entry.source = 'dsh-runtime';
          this.lastByProvider.set(provider.provider_id, { models: entry.models, collected_at: entry.collected_at });
        }
        if (mayUseNetwork) entry.provider_network_allowed = true;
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
   * Debounced refresh for event-driven triggers (`llm/adapters-updated`,
   * `app-boot/config-reload`). A burst of adapter changes must produce one
   * collection, not one per event.
   */
  scheduleRefresh(reason = 'debounced', delayMs = 1500) {
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      void this.refresh({ allowNetwork: this.config.catalog.allowProviderNetwork, reason }).catch(() => {});
    }, delayMs);
    this.refreshTimer.unref?.();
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

/**
 * Fill a catalog entry from `resolveModelInfo()`'s exact-metadata shape:
 * `{ context: { contextWindow }, defaultMaxTokens, inputModalities,
 *    reasoning: { efforts: [{ id, name }], defaultEffort } }`.
 * A missing field stays null; nothing is inferred.
 */
function applyModelInfo(entry, info) {
  if (!isRecord(info)) return entry;
  const caps = entry.capabilities;
  const context = isRecord(info.context) ? info.context : null;
  if (caps.context_window === null) caps.context_window = numberOrNull(context?.contextWindow);
  if (caps.max_output_tokens === null) caps.max_output_tokens = numberOrNull(info.defaultMaxTokens);
  if (!caps.input_modalities && Array.isArray(info.inputModalities)) caps.input_modalities = info.inputModalities;
  const reasoning = isRecord(info.reasoning) ? info.reasoning : null;
  if (caps.reasoning_efforts === null && Array.isArray(reasoning?.efforts)) {
    caps.reasoning_efforts = reasoning.efforts
      .map(effort => (isRecord(effort) ? effort.id : effort))
      .filter(effort => typeof effort === 'string' && effort);
  }
  if (caps.default_reasoning_effort === null && typeof reasoning?.defaultEffort === 'string') {
    caps.default_reasoning_effort = reasoning.defaultEffort;
  }
  if (typeof info.name === 'string' && info.name) entry.display_name = info.name;
  if (typeof info.description === 'string') entry.description = info.description;
  if (entry.capability_source === 'dsh-runtime') entry.capability_source = 'dsh-runtime+resolveModelInfo';
  return entry;
}

/**
 * Map one model record onto the catalog contract.
 *
 * The field names below are the ones `@deepseek-ai/dsh-llm@0.2.1-rc.2` actually
 * normalizes (`normalizeModelInfo`): the context window is nested under
 * `context.contextWindow`, the output ceiling is `defaultMaxTokens`, reasoning
 * efforts are `reasoning.efforts[].id`, and tool support is `toolUpdate`.
 * Anything the source omits stays null — never inferred from a model name.
 */
function normalizeModel(providerId, model) {
  if (!isRecord(model)) return null;
  const model_id = model.id ?? model.model ?? model.modelId;
  if (typeof model_id !== 'string' || !model_id) return null;
  const reasoning = isRecord(model.reasoning) ? model.reasoning : null;
  const efforts = Array.isArray(reasoning?.efforts)
    ? reasoning.efforts.map(effort => (isRecord(effort) ? effort.id : effort))
      .filter(effort => typeof effort === 'string' && effort)
    : Array.isArray(model.reasoningEfforts) ? model.reasoningEfforts
      : Array.isArray(model.reasoning_efforts) ? model.reasoning_efforts : null;
  const modalities = Array.isArray(model.inputModalities) ? model.inputModalities
    : Array.isArray(model.input_modalities) ? model.input_modalities : null;
  const context = isRecord(model.context) ? model.context : null;
  return {
    model_id,
    provider_id: providerId,
    display_name: stringOr(model.name ?? model.displayName ?? model.label, model_id),
    description: typeof model.description === 'string' ? model.description : null,
    enabled: typeof model.enabled === 'boolean' ? model.enabled : null,
    selectable: typeof model.selectable === 'boolean' ? model.selectable : true,
    capabilities: {
      context_window: numberOrNull(context?.contextWindow ?? model.contextWindow ?? model.maxContextTokens),
      max_output_tokens: numberOrNull(model.defaultMaxTokens ?? model.maxOutputTokens ?? model.max_output_tokens),
      input_modalities: modalities,
      // Absence of the field means "not reported", not "unsupported".
      tools: model.toolUpdate === 'in-history' || model.toolUpdate === 'addition-only' ? true
        : typeof model.supportsTools === 'boolean' ? model.supportsTools
          : typeof model.tools === 'boolean' ? model.tools : null,
      reasoning_efforts: efforts,
      default_reasoning_effort: typeof reasoning?.defaultEffort === 'string' ? reasoning.defaultEffort : null,
    },
    capability_source: 'dsh-runtime',
    health: { state: 'unknown', failure_class: null, retry_at: null, last_observed_at: null },
  };
}

const stringOr = (value, fallback) => (typeof value === 'string' && value ? value : fallback);
const numberOrNull = value => (Number.isFinite(Number(value)) ? Number(value) : null);
