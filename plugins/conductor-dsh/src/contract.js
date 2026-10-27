// The service ↔ panel ↔ tool contract, written down and checked.
//
// The panel renders specific fields of `service.status()`; the tools render the
// same document. When the shape drifts, a browser cannot tell "empty" from
// "broken" — it silently renders `undefined`. This module is the single place
// that names the fields the renderers rely on, and `validateStatusDocument`
// walks them at the API boundary so drift surfaces as an explicit diagnostic.
import { GROUPS } from './health.js';

/** Top-level fields every surface consumes. */
export const STATUS_FIELDS = Object.freeze([
  'identity', 'enabled', 'mode', 'config_origin', 'capabilities',
  'projects', 'health', 'catalog', 'approvals', 'mcp', 'control_plane',
]);

/** Identity fields the panel header renders. */
export const IDENTITY_FIELDS = Object.freeze([
  'profile_id', 'plugin_instance_id', 'plugin_package_version', 'plugin_loaded_revision',
]);

/** Fields of one MCP connection view the panel and receipts render. */
export const MCP_CONNECTION_FIELDS = Object.freeze([
  'connection_key', 'state', 'surface', 'tools_revision', 'tool_count',
  'discovery_completed', 'negotiated_protocol',
]);

/**
 * Check one status document against the contract.
 * @returns a list of human-readable problems; empty means the document is complete.
 */
export function validateStatusDocument(doc) {
  const problems = [];
  if (!doc || typeof doc !== 'object') return ['status document is not an object'];
  for (const field of STATUS_FIELDS) {
    if (doc[field] === undefined) problems.push(`missing field ${field}`);
  }
  const identity = doc.identity;
  if (!identity || typeof identity !== 'object') problems.push('identity is not an object');
  else for (const field of IDENTITY_FIELDS) {
    if (identity[field] === undefined) problems.push(`missing identity.${field}`);
  }
  const layers = doc.health?.layers;
  if (!layers) problems.push('missing health.layers');
  else for (const group of GROUPS) {
    const layer = layers[group];
    if (!layer || typeof layer.state !== 'string') problems.push(`health layer ${group} has no state`);
  }
  if (!Array.isArray(doc.projects)) problems.push('projects is not an array');
  const connections = doc.mcp?.connections;
  if (!Array.isArray(connections)) problems.push('mcp.connections is not an array');
  else {
    for (const connection of connections) {
      if (!connection || typeof connection !== 'object') { problems.push('mcp.connections holds a non-object'); continue; }
      for (const field of MCP_CONNECTION_FIELDS) {
        if (connection[field] === undefined) problems.push(`mcp connection ${connection.connection_key ?? '?'} lacks ${field}`);
      }
    }
  }
  return problems;
}
