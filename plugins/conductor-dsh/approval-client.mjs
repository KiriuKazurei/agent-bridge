// Optional client for the user's native approval/request answerer. No policy changes.
// Every request re-discovers the desktop service, so a restart or token rotation
// during the wait is survivable without replaying a native tool or a decision.
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const LOOPBACK = /^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\]):\d+$/;
const TRANSIENT_CODES = ['ECONNREFUSED', 'ECONNRESET', 'EHOSTUNREACH', 'ENETUNREACH', 'UND_ERR_SOCKET', 'UND_ERR_CONNECT_TIMEOUT'];

/**
 * One failure mode the bridge must never confuse with a decision: the service is
 * simply not there yet. `retryable` covers restart/rotation; `status` is kept so
 * a caller can tell `approval_binding` (409) from an authorization error.
 */
export class ApprovalBridgeError extends Error {
  constructor(message, { retryable = false, status = null, code = null } = {}) {
    super(message);
    this.name = 'ApprovalBridgeError';
    this.retryable = retryable;
    this.status = status;
    this.code = code;
  }
}

export async function connectApprovalBridge(project) {
  const descriptorPath = path.join(project, '.conductor', 'approval-bridge.json');
  const discover = async () => {
    let descriptor;
    try { descriptor = JSON.parse(await readFile(descriptorPath, 'utf8')); }
    catch (error) {
      throw new ApprovalBridgeError('invalid approval bridge descriptor: ' + String(error), { retryable: error.code === 'ENOENT' });
    }
    if (descriptor.version !== 1 || !LOOPBACK.test(descriptor.url) || typeof descriptor.token !== 'string'
      || !descriptor.token) throw new ApprovalBridgeError('invalid approval bridge descriptor');
    return descriptor;
  };
  await discover();
  const call = async (route, body, signal) => {
    const descriptor = await discover();
    let response;
    try {
      response = await fetch(descriptor.url + route, {
        method: body ? 'POST' : 'GET',
        redirect: 'error',
        signal: AbortSignal.any([AbortSignal.timeout(5000), ...(signal ? [signal] : [])]),
        headers: { Authorization: 'Bearer ' + descriptor.token, ...(body ? { 'Content-Type': 'application/json' } : {}) },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
    } catch (error) {
      throw new ApprovalBridgeError(String(error?.message ?? error), {
        retryable: TRANSIENT_CODES.includes(error?.cause?.code) || error?.name === 'TimeoutError',
        code: error?.cause?.code ?? error?.name ?? null,
        status: null,
      });
    }
    let result;
    try { result = await response.json(); }
    catch { throw new ApprovalBridgeError(`approval bridge returned a non-JSON body for ${route}`, { status: response.status }); }
    if (!response.ok) {
      const rotated = response.status === 401 && (await discover()).token !== descriptor.token;
      throw new ApprovalBridgeError(result.error + ': ' + (result.message || ''), {
        retryable: rotated, status: response.status, code: typeof result.error === 'string' ? result.error : null,
      });
    }
    return result;
  };
  return {
    context: (nativeSessionId, signal) => call('/api/approval/context?native_session_id=' + encodeURIComponent(nativeSessionId), null, signal),
    submit: (request, signal) => call('/api/approvals/request', request, signal),
    async wait(item, signal) {
      while (Date.now() / 1000 < item.expires_at) {
        signal?.throwIfAborted();
        let current;
        try { current = await call('/api/approval?id=' + encodeURIComponent(item.approval_id), null, signal); }
        catch (error) {
          signal?.throwIfAborted();
          const transient = error.retryable || error.code === 'ENOENT';
          if (!transient) throw error;
          await delay(400, undefined, { signal });
          continue; // Only re-read approval status; never replay a native tool or a human decision.
        }
        signal?.throwIfAborted();
        if (current.fingerprint !== item.fingerprint) throw new ApprovalBridgeError('approval fingerprint changed');
        if (Date.now() / 1000 >= item.expires_at) return 'unavailable';
        if (current.status === 'decided') return current.decision.outcome;
        if (['cancelled', 'expired', 'resolved'].includes(current.status)) return 'cancelled';
        await delay(400, undefined, { signal });
      }
      return 'unavailable';
    },
    // Invoke only after matching native approval/decided has committed.
    acknowledge: (item, outcome, signal) => call('/api/approvals/ack', {
      approval_id: item.approval_id, fingerprint: item.fingerprint, outcome,
    }, signal),
  };
}
