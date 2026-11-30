# conductor-dsh

DSH 侧 Conductor 集成插件。安装一个包、配置一份文档，即可管理本机 Conductor 项目的连接、
原生执行、原生审批、模型目录，以及 **DSH 自己持有的 Conductor MCP 连接**的生命周期。

原生会话操作模块 `src/native-sessions.js` 消费各项目 `session-operations/` 独立队列：恢复桌面所选的原生 DSH 根会话，或把已预览的 Codex 历史导入新会话。只调用 Agent/Session/Persistence API，不 dispatch prompt；flush 后独立回读，消息/源指纹一致才返回完成。在线宿主具备 sessions/sessionPersistence 时，心跳增加 `native_sessions.v1`。旧进程需要重载插件才获得能力；在线却不支持时桌面会明确要求重载。详见 [会话发现与迁移](../../docs/SESSION_MIGRATION.md)。

需求合同见 [docs/DSH_PLUGIN_SPEC.md](../../docs/DSH_PLUGIN_SPEC.md)，它是本插件行为的唯一依据。
本 README 只说明**已实现的行为**与**如实降级的边界**。

## 0. 架构防线（防止同类 bug 再次发生）

开发中真实出现过、并已用结构手段堵住的缺陷类别：

| 缺陷类别 | 结构防线 |
|---|---|
| 翻译函数被当词典（`t.key` → 渲染 `undefined`） | client `makeTranslate` 包装器：查不到键时回退内置词典并在 console 报错，**永远不渲染 undefined**；`checkDictionaryParity` 在加载时比对中英键集 |
| 主题 token 名写错（整条 CSS 规则静默失效） | 所有 token 引用收敛到 `.cdh-root` 的**一个别名块**，每个别名带字面兜底；其余规则只消费 `--cdh-*` |
| Promise/函数混进 JSON 响应（序列化成 `{}`） | `util.assertJsonable` 在 API 边界拒绝非可序列化值并报出路径 |
| service↔panel 状态文档漂移 | `src/contract.js` 在 `/api/conductor-dsh status` 边界校验字段与分层完整性，缺失项写入日志并附 `contract_problems` |
| 无效的 `ctx.effect` 返回值导致激活失败 | 效果回调只返回清理函数或 undefined（本文件约定），返回值即契约 |
| 可执行文件路径注入 | `mcp.command` 只接受 `runtime.installation_ref` 清单里的 entrypoint 键名，绝对路径直接 `invalid_args` |
| 激活顺序导致的依赖缺失 | 必需服务走 `inject`，可选服务（connection 等）走 `ctx.inject([...], …)` 延迟装配 |
| 目录变更风暴 | 事件驱动刷新统一走 `catalog.scheduleRefresh` 去抖 |
| 响应丢失后把已投递事件当成新事件 | outbox 先持久化 `sent`，重试用同 seq/event_id；只有新激活才重置命名空间 |
| 旧服务端口/令牌继续被调用 | 发现文件 instance/base_url/token 变化即清连接并要求重新注册，注册后续同一 outbox |
| 空闲会话或同 revision 目录快照过期 | `SnapshotCadence` 按协商 stale 窗口与 payload 签名续发，服务重启后强制重发 |
| 回执词表在两端口径间漂移 | 插件发送前 `receiptStatus` 映射；服务端在幂等摘要前兼容旧词，响应只写规范词 |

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
  outbox 按激活持有独立序号：同激活串行落盘、失败回滚，新激活保留未确认事件并从 1 重编号；
  receipt 类事件永不合并，只有确定未投递的事件才允许压缩重编号，响应丢失时用同 seq/event_id
  重试。快照按协商 stale 窗口续发、目录按 payload 签名与 30 秒上限续发；发现文件换成新
  instance/base_url/token 时清空连接并要求重新注册，注册后续用同一 outbox。回执发送前把
  操作账本词映射为服务端词表（`accepted→received`、`blocked→failed`）。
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
  command: python                      # 必须是 installation_ref 清单里的 entrypoint 名称，不能是路径
  args: ["-m", "conductor.mcp_server"]
  cwd: E:\AI\agent bridge
runtime:
  installation_ref: E:\AI\agent bridge\plugins\conductor-dsh\installation-manifest.example.json
```

`runtime.installation_ref` 指向的清单格式见 `installation-manifest.example.json`：

```json
{
  "name": "conductor-local-install",
  "version": "0.2.0",
  "entrypoints": { "python": "E:\\AI\\agent bridge\\.venv\\Scripts\\python.exe" },
  "source_root": "E:\\AI\\agent bridge"
}
```

规则：`entrypoints` 是**唯一**可执行文件来源；`mcp.command` 只接受清单里的键名，
传绝对路径会被 `invalid_args` 拒绝；清单缺失、键名不存在或文件不存在都返回
`runtime_missing`，插件不会启动未核验的可执行文件，也不会联网下载运行时。

## 4. 已验收 / 未实机验收

**本机已真实验收**（在当前 profile 安装并激活后逐项执行）：

| 项 | 观测结果 |
|---|---|
| 插件激活 | `application: applied`，行 `include:conductor-dsh` = `fiberPhase: active` |
| 模型目录 | 6 个 provider / 29 个模型；上下文、输出上限、输入模态、原生 reasoning efforts 均来自 Host 实际报告；源缺失（如 shapi 的输出上限）如实为 `null` |
| MCP 作用域挂载 | `mcp.ensure` → `state=ready`、`discovery_completed=true`、**发现 32 个工具**、`tools_revision` 为 schema 内容哈希 |
| 工具目录刷新 | `mcp.refresh_tools` → `mechanism` 由 `mount` 变为 `sdk-client-remount`，内容未变则 revision 稳定 |
| 重连 / 停止 | `mcp.reconnect` → `dispose_and_rebuild`；`mcp.stop` → `disposed=true`（工具注册真实释放） |
| 外部宿主 | `target.host=cursor` → `external_host_action_required`，不伪重连 |
| 未核验运行时 | 清单缺失/键名不存在 → `runtime_missing`；`mcp.command` 传绝对路径 → `invalid_args` |
| 操作幂等 | 同 `request_id` 同内容复用原结果；同 id 不同内容 → `request_id was already used with different content` |
| 排空检查 | `plugin.prepare_reload` → `drained=true`，不自我卸载 |
| 诊断脱敏 | 导出 30 KB；`envRefs`/`headerRefs` 均为 `[redacted]`；全文无 key/Bearer/令牌 |
| 原生审批观察 | 真实捕获 `approval/asked → approval/decided`，`native-ui` 模式下标注 `answerer=observed-only` |
| legacy 配置迁移 | profile 旧块（`project`/`maxActive`/`autoDiscover`）→ `config=legacy-migrated` |
| 安全默认 | 还原后 `mcp.enabled=false`：不启动额外进程、不挂主控 MCP，`mcp.lifecycle.v1` 能力自动撤销 |

2026-11-07 增加控制面跨语言合同验收：真实 `conductor/bridge_control.py` 服务端 + 真实
`src/control.js` 子进程，覆盖注册、快照、事件、命令/回执、控制面换端口/令牌后的重发现注册与
旧回执词表归一；`tests/test_bridge_control.py` 29 passed，全量 pytest 254 passed、2 skipped。
详见 [TESTING.md](../../docs/TESTING.md)。这不是已安装插件在真实 DSH Host 上的重载验收。

**未实机验收**（依赖本仓库当前不存在的服务端或真实联调）：

- **已安装**的 `conductor-dsh` 在真实 DSH Host 上的全链路（当前 profile 启用的是
  `session-browser`，未安装/重载本插件）；服务端与客户端源码的双进程合同已通过，不能据此
  声明模型派发、真实命令回执或任务完成；
- 审批**桥接**闭环（asked → 提交核心 → 人工决定 → allowed-once → 原生执行 → decided → ack），当前只有 `native-ui` 观察链验证；
- 真实任务派发/取消/崩溃对账、429 冷却、交付与主控 accept 四门禁；
- Web 面板目视渲染（本会话无浏览器控制，仅验证了注册与资源）。

## 5. 安装

本 profile 采用**软链接安装**：`package.json` 中
`"conductor-dsh": "file:E:\\AI\\agent bridge\\plugins\\conductor-dsh"`，
因此直接编辑工作区源码即可生效，无需重新安装，只需在 Plugins 页把该行重新启用（或等 HMR）。

其他环境可用：

```powershell
# 推荐：由 DSH 自己链接这个 bundle
#   plugin_manager install_bundle(target = <本目录绝对路径>)
```

旧的离线安装器 `scripts/install-dsh-plugin.mjs` 只认识 0.2.0 的单文件布局
（`src/index.js` + `approval-client.mjs`）；0.3.0 拆成多模块后请使用软链接或 `plugin_manager`。
升级前先跑 `/conductor reload-check`：存在活动的、未知的或待审批的执行时不要卸载。

## 6. 明确不做的事

- 不保存第二套任务状态机，不直接改业务 SQLite，不自行 accept；
- 不接管 Codex / Cursor 的 stdio 管道，也不按进程名结束任何进程；
- 不把凭据复制给 Conductor，诊断不含密钥；
- 不把“在线”当作“模型可执行”，不把事件数换算成完成百分比；
- 不因为重连而重新派发任务。
