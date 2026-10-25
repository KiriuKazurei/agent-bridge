# conductor-dsh

DSH 侧 Conductor 集成插件。安装一个包、配置一份文档，即可管理本机 Conductor 项目的连接、
原生执行、原生审批、模型目录，以及 **DSH 自己持有的 Conductor MCP 连接**的生命周期。

需求合同见 [docs/DSH_PLUGIN_SPEC.md](../../docs/DSH_PLUGIN_SPEC.md)，它是本插件行为的唯一依据。
本 README 只说明**已实现的行为**与**如实降级的边界**。

## 1. 三种生命周期严格分开

| 生命周期 | 归属 | 本插件的动作 |
|---|---|---|
| 插件自身（Loader / HMR） | DSH | 排空检查、停止时发布最终事实 |
| Conductor supervisor / 业务 worker | Conductor | 只通过既有 supervisor 入口请求重启并回报回执 |
| 宿主 MCP 客户端连接（`mcp__conductor__*`） | **本插件** | `ensure / refresh_tools / reconnect / stop`，并记录真实 disposal handle |

`runtime.restart` 委派给 `conductor_restart`；插件绝不自己重启进程。
`plugin.prepare_reload` 只做排空检查，**不会**卸载自己。

## 2. 已实现能力

- **项目绑定**：只发现已有 `.conductor/config.toml` 的目录（不扫盘、不自动建配置）；规范真实路径并
  处理 Windows 大小写；每个项目一把消费者锁，第二个 profile 只得到冲突/只读状态，不抢锁；
  `profile_id` 稳定（来自 profile 目录，绝不是 PID），`plugin_instance_id` 每次激活变化。
- **原生执行**：沿用既有 mailbox 契约（`.request.json` → `.running.json` → `.state.json` /
  `.cancel` / `.error.log`、`presence.json` 心跳）；请求头生成后核对 requested / effective 路由，
  不一致即中止正常完成路径；发布工具调用/返回计数、`native_retries`（未知为 `null`）、
  `native_progress`、待审批列表；只有 dispose 得到确认才写终态与 `drained=true`；
  崩溃后重读 `.running.json`，无法确认句柄时保持 `unknown` 且不删除、不重派。
- **模型目录**：从 `llm.listProviders()/listModels()` 采集并脱敏；能力字段源缺失即 `null`，
  不凭模型名补齐；单 provider 失败保留上次成功目录并标 `complete:false`；
  `allowProviderNetwork:false` 时不访问 provider；`catalog_revision` 按内容计算，与时间无关；
  目录过期时保存路由返回 `catalog_stale`，不做“最相近模型”替换。
- **原生审批**：观察 `approval/asked` / `approval/decided`，并按 `session + callId` **唯一**关联
  `native_approval_id`（不唯一即 `unavailable`，绝不猜测）；`bridge-only` 模式注册
  `approval/request` 最外层 answerer，桥接不可达时**不**并行切回本地 UI；仅 `allowed-once`
  回给原生，且只有匹配的 `approval/decided` 已持久化后才 `/api/approvals/ack`；
  取消/超时后的迟到允许不再放行。
- **MCP 生命周期**：复用 `@deepseek-ai/dsh-mcp-client`，通过 `createScope` 建立**独立作用域**挂载，
  记录真实 disposal handle；状态机为
  `disabled / starting / ready / degraded / reconnecting / stopping / stopped / blocked`；
  发布 `tool_count`、`tools_revision`（按 schema 内容哈希）、最近成功时间、失败原因；
  自动重连所有权归宿主客户端，集成层只做显式操作；`Codex`/`Cursor` 一律返回
  `external_host_action_required`（等待宿主重连），绝不声称已重连。
- **管理面**：agent 工具 `conductor_dsh_status`、`conductor_dsh_models`、
  `conductor_dsh_bridge_operation`、`conductor_dsh_diagnostic`、`conductor_dsh_route`；
  人类命令 `/conductor …`；Web 面板（侧栏 “Conductor”）。三者调用**同一**服务实现。
- **控制面客户端**：按规格实现 `register / snapshots / events.batch / commands / operations`，
  含持久 outbox、连续 `ack_seq`、缺口重传、信封与错误码映射、仅 loopback、拒绝重定向。
  服务端不存在时如实报 `control_unavailable`，legacy mailbox 与审批 v1 继续工作。

## 3. 配置

见 `cordis.patch.yml` 的默认值与规格 §7。旧配置 `{project, autoDiscover, maxActive}` 会自动迁移为
`schemaVersion:1` 的等价结构（`origin` 字段报告是否为迁移而来）。默认值是**保守**的：

```yaml
mode: executor            # 不挂主控 MCP
approval.mode: native-ui  # 保持 DSH 现有审批行为
mcp.enabled: false        # 执行器安装不额外启动 MCP 进程
catalog.allowProviderNetwork: false
```

要启用 DSH 内的 Conductor MCP 连接：

```yaml
mode: controller            # 或 hybrid
mcp:
  enabled: true
  controllerSessionIds: ["session-…"]   # 只有这些主控会话获得 mcp__conductor__* 工具
  transport: stdio
  command: python.exe                  # 相对 runtime.installation_ref 的清单条目，不接受绝对路径
  args: ["-m", "conductor.mcp_server"]
  cwd: E:\AI\agent bridge
runtime:
  installation_ref: E:\AI\agent bridge\安装清单.json
```

`runtime.installation_ref` 缺失或无法核验时返回 `runtime_missing`，插件不会启动未核验的可执行文件，
也不会联网下载运行时。

## 4. 已验收 / 未实机验收

**本机已验证**（插件真实加载、Host 检查）：

- 插件行激活、`Config` schema 可读、工具/命令/面板注册存在；
- 分层健康逐项输出，rollup 明确标注“不是事实”；
- `mcp.enabled=false` 时 `mcp.ensure` 返回 `capability_unavailable`（不伪造成功）；
- `plugin.prepare_reload` 只列排空清单；
- 诊断导出不含 key / 令牌 / prompt / 工具参数。

**未实机验收**（依赖本仓库当前不存在的服务端或真实联调）：

- `/api/bridge/v1/*` 全链路（Conductor 侧尚未实现）；
- 真实原生审批闭环（asked → 桥接 → 人工决定 → allowed-once → 原生执行 → decided → ack）；
- 真实派发/取消/崩溃对账、429 冷却、交付与主控 accept 四门禁；
- Web 面板的目视渲染效果（本会话无浏览器控制，仅验证了注册与资源）。

## 5. 安装

```powershell
# 推荐：由 DSH 自己安装/链接这个 bundle
#   plugin_manager install_bundle(target = <本目录绝对路径>)
```

旧的离线安装器 `scripts/install-dsh-plugin.mjs` 只认识 0.2.0 的单文件布局
（`src/index.js` + `approval-client.mjs`）；0.3.0 拆成多模块后请使用 `plugin_manager`，
或在 profile 中重新链接本目录。升级前先跑 `/conductor reload-check`：存在活动的、未知的或待审批的
执行时不要卸载。

## 6. 明确不做的事

- 不保存第二套任务状态机，不直接改业务 SQLite，不自行 accept；
- 不接管 Codex / Cursor 的 stdio 管道，也不按进程名结束任何进程；
- 不把凭据复制给 Conductor，诊断不含密钥；
- 不把“在线”当作“模型可执行”，不把事件数换算成完成百分比；
- 不因为重连而重新派发任务。
