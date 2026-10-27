// Identity: who this activation is. profile_id is stable across restarts and is
// never a PID; plugin_instance_id changes on every activation. The loaded
// revision is the content hash of the runtime files, not the package version.
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import { contentRevision, profileRootHint, sha256Hex } from './util.js';

export const PROTOCOL = 'conductor-dsh-control';
export const PROTOCOL_VERSIONS = [1];
export const API_VERSION = 'bridge-control/1';

/**
 * Modules can only be advertised when their implementation is live and its
 * dependencies answered. `approvals.v1` requires the bridge answerer to be
 * registered, `mcp.lifecycle.v1` requires the host MCP client package to load.
 */
export function buildCapabilities({ approvalArmed, mcpArmed, controlArmed }) {
  const capabilities = ['sessions.v1', 'models.v1', 'execution.mailbox.v1'];
  if (approvalArmed) capabilities.push('approvals.v1');
  if (mcpArmed) capabilities.push('mcp.lifecycle.v1');
  if (controlArmed) capabilities.push('control.v1');
  return capabilities;
}

export class Identity {
  constructor({ ctx, packageMeta, files }) {
    this.ctx = ctx;
    this.instanceId = `plugin-${randomUUID()}`;
    this.startedAt = Math.floor(Date.now() / 1000);
    this.pid = process.pid;
    this.packageVersion = packageMeta.version;
    this.protocol = PROTOCOL;
    this.supportedVersions = PROTOCOL_VERSIONS;
    this.apiVersion = API_VERSION;
    const hint = profileRootHint(packageMeta.dir);
    this.profileDir = hint.profile_dir;
    this.profileSource = hint.source;
    // `shared` marks an identity that cannot distinguish profiles on this
    // machine; it is surfaced so a multi-profile conflict is diagnosable.
    this.profileShared = hint.shared === true;
    this.profileSeed = hint.profile_dir;
    this.profileId = 'profile-' + sha256Hex(String(this.profileSeed)).slice(0, 16);
    this.hostVersion = readHostVersion();
    this.revision = contentRevision(Object.fromEntries(files.map(file => [file, readSafe(file)])));
    this.moduleRevision = readSafe(path.join(packageMeta.dir, 'src', 'index.js'));
    // The consumer-lock owner. Stable for this activation only; the lock file
    // itself carries it so a second profile can tell whose claim it is.
    this.lockOwner = `owner-${randomUUID()}`;
  }

  /** The register payload identity block; secrets never appear here. */
  registerPayload(extra = {}) {
    return {
      plugin: { name: 'conductor-dsh', version: this.packageVersion, revision: this.revision },
      dsh: { version: this.hostVersion, profile_id: this.profileId },
      supported_versions: this.supportedVersions,
      ...extra,
    };
  }

  describe() {
    return {
      profile_id: this.profileId,
      profile_id_source: this.profileSource,
      plugin_instance_id: this.instanceId,
      plugin_package_version: this.packageVersion,
      plugin_loaded_revision: this.revision,
      activation_started_at: this.startedAt,
      host: { version: this.hostVersion, pid: this.pid, process_started_at: this.startedAt },
      protocol: this.protocol,
      supported_versions: this.supportedVersions,
      api_version: this.apiVersion,
    };
  }
}

function readSafe(file) {
  try { return sha256Hex(readFileSync(file, 'utf8')); }
  catch { return null; }
}

function readHostVersion() {
  // The Host reports its own version; when the API is absent we say unknown
  // rather than inventing the deployment's number.
  try {
    const profile = globalThis.process?.env?.DSH_VERSION;
    if (typeof profile === 'string' && profile) return profile;
  } catch {}
  return 'unknown';
}
