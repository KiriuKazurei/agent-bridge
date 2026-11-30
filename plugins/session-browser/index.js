// Host half of session-browser: the Bridge-facing surface.
//
// One activation wires, in order:
//   1. identity — stable profile id, per-activation instance id and bridge
//      token, and the hash of the files actually loaded;
//   2. the approval observer — pending native approvals per session;
//   3. the binding — which session the Bridge selected, with its requested
//      route, recovered from the last published descriptor when possible;
//   4. the dispatcher — the attempt lifecycle over the documented mailbox
//      artifacts, with restart recovery that never re-dispatches;
//   5. the session catalog — the role/state/bindability snapshot;
//   6. the two transports — the token-guarded Bridge route and the panel
//      route on the shared `/api` channel;
//   7. discovery and heartbeat, then a first publish.
//
// The plugin owns no task state machine: the binding records a selection, the
// dispatcher reports facts about prompts it admitted, and every decision
// (which task, when, with which route) stays with the Bridge that calls in.
import path from 'node:path';
import { PACKAGE_ROOT, loadedRevision, profileId, nowSec } from './util.js';
import { createIdentity, BridgeService, registerBridgeRoute, registerPanelRoute } from './bridge.js';
import { SessionCatalog } from './sessions.js';
import { Binding } from './binding.js';
import { Dispatcher } from './dispatch.js';
import { Presence } from './presence.js';
import { ApprovalObserver } from './approvals.js';

const RUNTIME_FILES = ['index.js', 'bridge.js', 'sessions.js', 'binding.js', 'dispatch.js',
  'presence.js', 'approvals.js', 'util.js', 'client.js'].map(file => path.join(PACKAGE_ROOT, file));

export const name = 'session-browser';
// No hard service requirements: every dependency is optional and is reached
// through ctx.get() or the deferred ctx.inject(), so a reduced composition
// still loads and reports what it cannot do.

export async function apply(ctx) {
  const logger = ctx.logger;

  const revision = {
    profile_id: profileId(),
    hash: await loadedRevision(RUNTIME_FILES),
  };
  const identity = createIdentity(revision);

  const approvals = new ApprovalObserver({ ctx, logger });
  approvals.apply();

  const binding = new Binding({ logger });
  const dispatcher = new Dispatcher({
    ctx, binding, logger,
    revision: { instance_id: identity.instance_id, hash: revision.hash },
  });
  const presence = new Presence({ ctx, identity, binding, logger });
  const catalog = new SessionCatalog({ ctx, binding, attempts: dispatcher, approvals });
  const service = new BridgeService({ ctx, identity, catalog, binding, dispatcher, presence, logger });
  dispatcher.catalog = service;

  // --- recover the last published binding -----------------------------------
  await presence.discoverRoots();
  const previous = await presence.previousBinding();
  if (previous !== null) {
    const exists = async sessionId => (await service.rowOf(sessionId).catch(() => null)) !== null;
    const recovered = binding.recover(previous, exists);
    if (recovered !== null) {
      logger.info?.(`session-browser: recovered bridge session ${recovered.session_id}`);
    }
  }

  // --- restart recovery: unknown, never re-dispatched ------------------------
  await dispatcher.recover([...presence.roots.values()].map(root => path.join(root, '.conductor', 'dsh')));

  // --- transports -------------------------------------------------------------
  const disposers = [];
  const bridgeRoute = registerBridgeRoute(ctx, service, identity);
  const panelRoute = registerPanelRoute(ctx, service, identity);
  disposers.push(() => bridgeRoute?.());
  disposers.push(() => panelRoute?.());

  // --- discovery and heartbeat -------------------------------------------------
  await presence.publishAll();
  presence.start();

  logger.info?.(`session-browser: active (profile=${revision.profile_id}, instance=${identity.instance_id}, `
    + `route=${presence.baseUrl() ?? 'unreachable'}/api/session-browser, roots=${presence.roots.size})`);

  ctx.effect(() => async () => {
    await dispatcher.dispose();
    await presence.stop();
    for (const dispose of disposers) {
      try { dispose(); } catch (error) {
        logger.warn?.(`session-browser dispose: ${error instanceof Error ? error.message : String(error)}`);
      }
    }
    logger.info?.(`session-browser: stopped at ${nowSec()}`);
  }, 'session-browser.stop');
}
