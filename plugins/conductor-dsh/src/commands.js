// `/conductor` — the human entry point. It shares one implementation with the
// agent tools and the Web panel, and it never approves anything on the user's
// behalf: approval decisions stay in DSH or in Conductor's own human channel.
export function registerCommand({ ctx, service, logger }) {
  return ctx.commands.register({
    name: 'conductor',
    description: 'Inspect and manage the Conductor bridge and its DSH MCP connection: status, models, sessions, catalog/mcp operations, diagnostics, reload drain check.',
    input: { hint: 'status | models [--refresh] | sessions | mcp <status|ensure|refresh|reconnect|stop> | catalog refresh | diagnostics [export] | reload-check | operation <type> [--json]' },
    async handler({ rawInput, agent }) {
      const argv = String(rawInput ?? '').trim().split(/\s+/).filter(Boolean);
      const json = argv.includes('--json');
      const command = argv.filter(item => item !== '--json');
      try {
        const result = await dispatch(command, { service, agent });
        const text = typeof result === 'string' ? result : JSON.stringify(result, null, 2);
        return { kind: 'success', text };
      } catch (error) {
        logger.warn?.(`conductor-dsh command: ${error?.message ?? String(error)}`);
        return { kind: 'error', text: `${error?.code ? error.code + ': ' : ''}${error?.message ?? String(error)}` };
      }
      function dispatch(words, context) {
        const [first, second] = words;
        switch (first ?? 'status') {
          case 'status': return renderStatus(context.service);
          case 'models': return models(context.service, words.includes('--refresh'));
          case 'sessions': return sessions(context.service);
          case 'diagnostics': return words.includes('export')
            ? context.service.exportDiagnostics().then(file => `exported ${file.path} (${file.bytes} bytes, sha256 ${file.sha256.slice(0, 16)}…)`)
            : context.service.diagnostics.snapshot();
          case 'catalog': return catalog(context.service, second ?? 'refresh');
          case 'mcp': return mcp(context.service, second ?? 'status');
          case 'reload-check': return context.service.prepareReload();
          case 'operation': return operation(context.service, words.slice(1));
          default: throw Object.assign(new Error(`unknown subcommand "${first}"`), { code: 'invalid_args' });
        }
      }
    },
  });
}

async function renderStatus(service) {
  const status = await service.status();
  const lines = [
    `conductor-dsh ${status.identity.plugin_package_version} · revision ${status.identity.plugin_loaded_revision.slice(0, 12)}`,
    `profile ${status.identity.profile_id} (${status.identity.profile_id_source}) · instance ${status.identity.plugin_instance_id.slice(-8)} · mode ${status.mode} · config ${status.config_origin}`,
    `capabilities: ${status.capabilities.join(', ') || '(none)'}`,
    '',
    '分层健康（各自独立，不合并为一个“正常”）：',
  ];
  for (const [group, layer] of Object.entries(status.health.layers)) {
    lines.push(`  ${group.padEnd(14)} ${layer.state}${layer.detail ? '  ' + JSON.stringify(layer.detail) : ''}`);
  }
  lines.push('', `项目：${status.projects.length ? '' : '未绑定'}`);
  for (const project of status.projects) {
    lines.push(`  ${project.project_path} [${project.role}${project.conflict ? ` · 冲突 ${project.conflict}` : ''}]`);
    lines.push(`    主项目=${project.bound.main_project}`);
    lines.push(`    任务工作区=${project.bound.task_workspace}`);
    lines.push(`    DSH 原生父会话=${project.bound.dsh_parent_session ?? '未绑定'} · Conductor 主控聊天=${project.bound.conductor_controller_chat ?? '由核心解析'}`);
  }
  const catalog = status.catalog;
  lines.push('', `模型目录：revision=${String(catalog.catalog_revision)} stale=${String(catalog.stale)} complete=${String(catalog.complete)} providers=${catalog.providers.length} ${catalog.allow_provider_network ? '(may query providers)' : '(config/cache only)'}`);
  if (status.approvals) {
    lines.push(`审批：mode=${status.approvals.mode} answerer=${status.approvals.answerer} pending=${status.approvals.pending}`);
  }
  if (status.mcp) {
    lines.push(`MCP：enabled=${String(status.mcp.enabled)} server=${status.mcp.server_name} connections=${status.mcp.connections.length}`);
    for (const connection of status.mcp.connections) {
      lines.push(`  ${connection.connection_key}: ${connection.state} · tools=${String(connection.tool_count)} · revision=${String(connection.tools_revision)} · discovery=${String(connection.discovery_completed)}`);
    }
    for (const host of status.mcp.external_hosts) lines.push(`  外部宿主 ${host.host}: ${host.state}（仅报告，不管理其进程）`);
  }
  const control = status.control_plane;
  lines.push(`控制面：available=${String(control.available)} discovery=${String(control.discovery)}${control.degraded_note ? ' · ' + control.degraded_note : ''}`);
  lines.push(`活动执行：${status.active_attempts.length ? status.active_attempts.join(', ') : '无'}`);
  return lines.join('\n');
}

async function models(service, refresh) {
  if (refresh) {
    const result = await service.refreshCatalog({ allow_provider_network: true });
    if (result.status !== 'succeeded') return `${result.type}: ${result.status} — ${result.error?.message ?? ''}`;
  }
  const catalog = await service.models();
  const lines = [`catalog revision=${String(catalog.catalog_revision)} stale=${String(catalog.stale)} complete=${String(catalog.complete)}`];
  for (const provider of catalog.providers) {
    lines.push(`${provider.provider_id} (${provider.display_name}) auth=${provider.auth_state} models=${provider.model_count}${provider.error ? ' error=' + provider.error : ''}`);
    for (const model of provider.models) {
      const caps = model.capabilities ?? {};
      lines.push(`  ${model.model_id}  context=${String(caps.context_window)} max_output=${String(caps.max_output_tokens)} tools=${String(caps.tools)} efforts=${caps.reasoning_efforts === null || caps.reasoning_efforts === undefined ? 'null' : JSON.stringify(caps.reasoning_efforts)}`);
    }
  }
  return lines.join('\n');
}

async function sessions(service) {
  const snapshot = await service.sessions();
  if (!snapshot.sessions.length) return '当前没有可报告的 DSH 会话。';
  return snapshot.sessions.map(session => `${session.session_id} role=${session.role} state=${session.state} bindable=${String(session.bindable)}${session.blocked_reason ? ' · ' + session.blocked_reason : ''}`).join('\n');
}

async function catalog(service, action) {
  if (action !== 'refresh') return '用法：/conductor catalog refresh';
  const operation = await service.refreshCatalog({ allow_provider_network: false });
  return `${operation.type}: ${operation.status}${operation.error ? ' — ' + operation.error.message : ''}`;
}

async function mcp(service, action) {
  const operation = await service.mcpAction(action);
  const result = operation.result ?? {};
  if (operation.error) return `${operation.type}: ${operation.status} — ${operation.error.code}: ${operation.error.message}`;
  const lines = [`${operation.type}: ${operation.status}`];
  if (result.connections) {
    for (const connection of result.connections) {
      lines.push(`  ${connection.connection_key}: ${connection.state} tools=${String(connection.tool_count)} revision=${String(connection.tools_revision)}`);
    }
  } else {
    for (const key of ['connection_state', 'tool_count', 'tools_revision', 'discovery_completed', 'disposed', 'mechanism']) {
      if (result[key] !== undefined) lines.push(`  ${key}=${String(result[key])}`);
    }
  }
  return lines.join('\n');
}

async function operation(service, words) {
  const type = words[0];
  if (!type) throw Object.assign(new Error('用法：/conductor operation <type> [--json]'), { code: 'invalid_args' });
  const result = await service.operation({ type, parameters: {} }, { actor: 'human' });
  return result;
}
