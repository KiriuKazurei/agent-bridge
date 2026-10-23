// Optional client for the user's native approval/request answerer. No policy changes.
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

export async function connectApprovalBridge(project) {
  const descriptor = JSON.parse(await readFile(path.join(project, '.conductor', 'approval-bridge.json'), 'utf8'));
  if (descriptor.version !== 1 || !/^http:\/\/127\.0\.0\.1:\d+$/.test(descriptor.url) || typeof descriptor.token !== 'string')
    throw Error('invalid approval bridge descriptor');
  const call = async (route, body, signal) => {
    const response = await fetch(descriptor.url + route, {
      method: body ? 'POST' : 'GET', signal: AbortSignal.any([AbortSignal.timeout(5000), ...(signal ? [signal] : [])]),
      headers: { Authorization: 'Bearer ' + descriptor.token, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {})
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error + ': ' + (result.message || ''));
    return result;
  };
  return {
    context: (nativeSessionId, signal) => call('/api/approval/context?native_session_id=' + encodeURIComponent(nativeSessionId), null, signal),
    submit: (request, signal) => call('/api/approvals/request', request, signal),
    async wait(item, signal) {
      while (Date.now() / 1000 < item.expires_at) {
        signal?.throwIfAborted();
        const current = await call('/api/approval?id=' + encodeURIComponent(item.approval_id), null, signal);
        signal?.throwIfAborted();
        if (current.fingerprint !== item.fingerprint) throw Error('approval fingerprint changed');
        if (Date.now() / 1000 >= item.expires_at) return 'unavailable';
        if (current.status === 'decided') return current.decision.outcome;
        if (['cancelled', 'expired', 'resolved'].includes(current.status)) return 'cancelled';
        await delay(400, undefined, { signal });
      }
      return 'unavailable';
    },
    // Invoke only after matching native approval/decided has committed.
    acknowledge: (item, outcome, signal) => call('/api/approvals/ack', {
      approval_id: item.approval_id, fingerprint: item.fingerprint, outcome
    }, signal)
  };
}
