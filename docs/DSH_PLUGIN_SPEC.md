# DSH Conductor 集成插件：功能与接口规格

修订：草案 1；日期：2026-10-25。面向 DSH 插件开发者、Conductor 核心与桌面开发者。

实现核对（2026-11-06）：`conductor/bridge_control.py` 已提供 §4.3 的 HTTP 控制面，由
`conductor.panel.create_server` 承载；尚不能据此声明独立 headless 服务或真实宿主全链路验收。
同实例重复注册刷新能力及运行信息，保留连接 ID、事件游标和命令；profile 身份不可更换。
管理命令按在线实例选择，历史过期实例不阻塞选择；多个在线候选仍拒绝自动选择，显式连接须匹配 profile。
目录刷新及 MCP 生命周期动作须具备协商能力；`mcp.status` 和排空检查仍可用于未启用 MCP 的执行器。
事件批次先暂存并校验，拒绝批次不发布部分事实；连续前缀落盘后才 ack，序号缺口仍返回 `gap_from`。
当前验证及插件侧互通缺口统一记录在 [TESTING.md](TESTING.md)。以下“新增”描述保留目标契约含义，
不代表全部字段、独立服务形态和真实操作均已验收。

实现核对（2026-11-07）：插件控制客户端已补齐 outbox 激活命名空间与 sent/缺口语义、快照 TTL/目录
签名续期、服务实例变化后的重新发现与注册，以及操作账本词到回执词表的映射。服务端在接受回执时
兼容旧插件词表（`accepted→received`、`completed→succeeded`、`blocked/cancelled→failed`），在
幂等摘要前归一，响应与持久化仍只输出规范词。真实 Python 服务端与真实 JS 客户端的双进程合同已
通过；仍未在已安装插件与真实 DSH Host 上重载验收，不能据此声明实机全链路完成。

本文定义将 Conductor 相关能力整合进一个 DSH 插件的目标方案。**不是功能已完成声明，也不是立即修改 DSH profile、启动模型或升级运行插件的操作指令。** 现有能力以本次仓库源码为依据；新增接口统一标为“新增”，必须在双方实现并完成版本协商后使用。

## 1. 目标与边界

用户只安装、启用和升级一个 `conductor-dsh` 插件，即可管理 DSH 与 Conductor 的连接、模型目录、原生执行、审批桥接、连接诊断及 DSH 内 Conductor MCP 的生命周期。

统一入口不意味着把业务核心搬进插件：

| 组件 | 权威职责 |
|---|---|
| Conductor 核心 / SQLite | 项目、主控身份、任务所有权、计划/DAG、attempt、预算、配置修订、审批决定、交付校验与验收 |
| DSH 集成插件 | 真实 profile/会话/模型目录，原生执行句柄，原生审批 answerer，执行事实与进度，自己创建的 MCP 客户端作用域与连接 |
| Conductor 桌面 | 显示上述事实；人工选择会话/模型、回复审批、请求刷新或重启；复用核心守卫 |
| Codex / Cursor 等外部 Harness | 拥有各自 MCP 客户端、聊天与工具缓存；由宿主自身执行实际重连 |

**插件不能接管外部 Harness 拥有的 stdio 管道或任意结束其进程。** 对 DSH 内连接可以直接管理；对 Codex/Cursor 连接只能经 Conductor 提供状态、工作进程重启与宿主重载请求/回执。宿主没有实现回执时必须显示“等待宿主重连”，不能写成已完成。

插件不保存第二套任务状态机，不直接改业务 SQLite，不自行 accept，不因为重连而重新派发任务，不复制模型凭据给 Conductor。执行子 Agent 默认不获得主控 Conductor MCP，避免递归规划、擅自派发或自验收。

```mermaid
flowchart LR
  C[父聊天 Codex / Cursor / DSH] --> M[各宿主自己的 MCP 客户端]
  M --> S[Conductor stdio supervisor]
  S --> K[Conductor 核心 / SQLite]
  U[Conductor 桌面] --> K
  P[单一 conductor-dsh 插件] -->|目录 / 事件 / 审批 / 命令回执| K
  K -->|持久任务 mailbox / 控制命令| P
  P --> D[DSH 原生会话 / 模型 / 工具 / 审批]
  P -->|仅 DSH 主控作用域| M
```

## 2. 当前基础与待补能力

下表是源码核对结果，不等于本次重新做过实机验收。历史异常的发生、修复与现场证据见 [异常交接记录](Conductor异常交接-2026-10-23.md)，不能把其中早期问题一律当作当前故障。

| 能力 | 当前源码基础 | 本规格要求补齐 |
|---|---|---|
| 单插件安装 | 已有 Cordis bundle、离线安装/升级、备份与漂移检查 | 一个管理入口整合执行、审批、模型与 MCP；升级检查覆盖所有已绑定项目 |
| 项目 / 会话发现 | `autoDiscover`、`presence.json`、cwd 校验、项目锁 | 稳定 profile/实例身份、角色化会话列表、多 profile 冲突提示、离线原因 |
| 模型选择 | `conductor_dsh_configure` 可明确保存 provider/model/effort；attempt 冻结路由 | 主动上报模型目录；桌面手动选择；能力校验与目录过期提示 |
| 模型目录 | 目前仅部分 configuration 失败后调用 `llm.listModels(provider)` 返回 `available_models` | 正常启动、显式刷新、目录变更时提供完整且脱敏的目录快照 |
| 原生执行 | mailbox、创建标准 preset 子会话、事件观察、取消、dispose/排空、实际路由核对 | 注册能力版本、结构化恢复/关联事实、协议校验与更清晰的状态说明 |
| 失败 / 限流 | 已有分类、原始错误、精确 provider/model 冷却、`reset_at`、进度事实 | 统一目录中的路由健康、分层错误来源、避免“在线=模型可执行”的错误判断 |
| 审批 | 核心持久化、GUI/父聊天入口、可恢复断连的客户端、原生审批状态观察 | 在同一插件实现原生 `approval/request` answerer，并验证原生决定回执 |
| MCP | stdio supervisor、业务 worker 重启、runtime_tools/runtime_call、宿主配置重载机制 | DSH 内作用域管理、工具目录刷新回执、生命周期 UI、外部宿主能力与所有权区分 |
| 重载 / 恢复 | 插件修订哈希、业务配置 revision、原 attempt 对账 | 统一诊断快照，明确区分插件重载、配置刷新、worker 重启与宿主 MCP 重连 |

## 3. 必需功能清单

### 3.1 安装、激活与项目绑定（P0）

1. 使用一个包名 `conductor-dsh`，内部模块可拆分为 discovery/catalog/executor/approval/mcp/diagnostics，但对用户只暴露一个插件与一份配置。
2. 使用 DSH 已提供的 Cordis、Agent、LLM、审批与 MCP 包。共享核心依赖沿用宿主的实例，不额外安装另一份核心来分裂作用域身份。
3. 项目以规范化真实路径识别；Windows 路径大小写、目录联接与 worktree 归属需一致处理。只发现已初始化的 `.conductor/config.toml` 项目，不扫描全磁盘、不自动创建项目配置。
4. 同一项目只允许一个执行队列消费者。`profile_id` 稳定，`plugin_instance_id` 每次激活变化，不能把进程 PID 当永久身份。第二 profile 只能显示冲突/只读状态，不能争抢或删除第一方的锁。
5. 绑定显示主项目、任务工作区、DSH 原生父会话、Conductor 主控聊天四种关系。父聊天 session 与 DSH 原生 session 不得混用。
6. 在线存在性与可派发性分开：需要插件在线、目标会话有效、路由明确、选项支持、冷却到期、并发允许和 Conductor 核心预检均通过，才可派发。

### 3.2 可用模型目录与手动路由（P0）

- 从 DSH 当前运行时 `llm.listProviders()`、`llm.listModels(provider)` 获取目录，保留原始 provider/model ID 与展示名称；不以展示名反推 ID。
- 上报“已配置且可解析的路由目录”，而非承诺模型当前一定能响应。账号认证、上游健康和模型可列举性分别表示；无法确认用 `unknown` / `null`，不能伪造已登录或零错误。
- 目录至少包含 provider/model、来源、是否启用、上下文与输出限制、输入模态、工具支持、原生 reasoning effort 枚举、目录修订与采集时间。源缺少的能力必须为 null，不凭模型名字补齐。
- 目录获取可能访问 provider。默认优先读取 DSH 已有缓存/配置；在 DSH API 不提供纯缓存模式时，显式声明该刷新可能访问 provider。禁止通过发起付费推理来“测试在线”。单 provider 超时不能清空其他成功目录。
- 启动后发布初始快照；配置变更时去抖更新；提供手动刷新。若 DSH 没有稳定目录变更事件，可用低频轮询；不得把未验证的事件名写进依赖合同。
- Conductor 桌面提供“DSH profile → 项目父会话 → provider → model → effort”的人工选择。展示精确 ID、能力来源、过期状态、冷却期限与请求/实际路由差异。
- `reasoning_effort` 的省略、null、具体字符串语义不同：省略保留设置，null 不向原生请求声明，字符串必须是该路由公开的原生值；不将 null 变成 off/high，也不编辑 provider 能力声明来通过预检。
- 保存配置不得派发模型。保存后返回磁盘和生效 revision；存在活动、待审批、取消未完成或 unknown 执行时按核心规则拒绝切换生效路由。已明确排空的失败不应被误判为仍在运行。
- 当前 P0 只设置**项目之后新 attempt 的默认路由**。单任务模型覆盖为 P1，需要扩展 dispatch 的 schema、审计与冻结合同；当前接口不接受它，不能给现有工具直接塞 `model_override` 等字段。
- 目录过期时可继续展示缓存，但禁止静默换模型。用户要保存不在新鲜目录中的路由，必须先刷新/重新校验；P0 返回明确错误，不以“最相近模型”替换。

### 3.3 原生执行、进度、取消与恢复（P0）

- 保留现有持久化 mailbox：一次 attempt 对应一次原生派发，先认领、后创建原生句柄；重复观察不能再次调用 followup。
- 绑定任务、attempt、原生父会话与原生执行子会话。实际执行前、请求头生成后分别记录 requested/effective 路由；不匹配即停止正常完成路径并报告，不能隐藏降级。
- 上报已知工具调用/返回计数、原生重试次数（未知为 null）、最后事件时间、待返回工具与声明的超时。不要把事件数或运行时长换算为“模型完成百分比”。
- 父聊天 wait 超时、MCP tools/call 超时、原生工具 overdue、上游模型失败分开报告。观察者超时不自动取消或重发原任务。
- 取消先请求原生 cancel，再等待 handle dispose/排空；只有明确证据才写 `drained=true`。执行槽不因 UI 关闭、插件心跳过期或等待超时直接释放。
- 插件崩溃后重读已有 `.running.json` 与原生事实。若 DSH 没有可靠的原生句柄再附着 API，报告 unknown 并保留占位，由核心对账；不得假装可以恢复句柄，也不得删除请求重派。
- 原生 completed、交付文件可解析、核心 completed、父 Agent accepted 是不同门禁。插件只报告执行事实；交付继续遵守 [现有 Agent 协议](AGENT_PROTOCOL.md) 和 schema。
- worktree、未提交基线、依赖结果集成和 Windows ACL 准备仍由 Conductor 管理。插件验证 cwd，不将权限问题通过关闭沙箱、扩大目录 ACL 或自动提权掩盖。

### 3.4 原生审批完整桥接（P0）

遵循 [APPROVAL_BRIDGE.md](APPROVAL_BRIDGE.md)，不另造审批状态机或给其 v1 请求加入新字段。

1. 同一插件观察 `session/event` 中的 `approval/asked` 与 `approval/decided`，并接入 `approval/request` answerer。
2. 通过原生会话、callId 与已持久化 asked 事件关联真正的 native_approval_id。现有 answerer 参数没有该 ID，关联不唯一时不得猜测。
3. 先发布 pending 原生审批状态，再向 Conductor 解析 context/提交；`409 approval_binding` 表示绑定尚未可见，可有界等待同一请求，不换 attempt/approval ID。
4. 将完整命令、cwd、权限、目标范围、原因与有效期提交到核心；主控接收方由核心任务所有权解析，插件不自报父聊天。
5. GUI 和父聊天共享同一决定。插件令牌不得调用人工决定接口；执行普通任务的授权不等于允许权限提升。
6. 用户决定为 `allowed-once` 后，仅将该结果返回给当前原生 answerer。DSH 原生服务提交匹配的 decided 事件后再 ack。`decided` 不能直接宣称原生权限已生效。
7. 单请求只能有一个 answerer。推荐“桥接优先；桥接尚未获得决定且已原子释放处理权时，才允许切回 DSH 本地 UI”。若现有 v1 无法证明处理权已释放，返回 unavailable，不启动并行回退；本地优先模式须在请求开始前选定。
8. 超时、取消、主控交接或动作变化后，拒绝迟到允许。服务重启继续查询同一 ID/指纹，不重放工具或历史允许。
9. 父聊天通过 inbox/wait 拉取。宿主没有事件唤醒能力时，显示“待主控读取”，不能承诺弹出 Codex 原生提权卡或唤醒空闲聊天。

### 3.5 MCP 生命周期管理（P0）

必须区分三件事：DSH 插件生命周期、Conductor supervisor/业务 worker 生命周期、宿主 MCP 客户端连接生命周期。

| 操作 | 应执行什么 | 不应附带什么 |
|---|---|---|
| 刷新模型目录 | 重新采集目录并发布快照 | 启动推理、换路由、重载整个 DSH |
| 刷新核心配置 | 调用已有 config_reload，返回修订 | 更换聊天身份或重置 attempt |
| 重启业务 worker | 经已有 supervisor/runtime 入口恢复同一绑定 | 结束原生 DSH 执行、重派未知业务调用 |
| 刷新 MCP 工具目录 | 通过宿主 SDK 重新发现 schema，原子替换成功目录 | 假装旧缓存已刷新、将半份目录注册上线 |
| 重连 DSH 内 MCP | 释放并重建自己拥有的客户端作用域 | 杀死 Codex/Cursor 的客户端进程 |
| 重载集成插件 | 先停止认领、处理活动执行与审批、再重建实例 | 因为 HMR 默认取消所有任务却不告知用户 |

DSH 内实现要求：

- 复用 DSH `@deepseek-ai/dsh-mcp-client`，不要再实现一套 MCP 协议栈。通过 Cordis 管理的独立作用域挂载/释放，记录真实 disposal handle；具体装配 API 随目标 DSH 版本核对。
- `serverName=conductor` 在该作用域唯一。父 Agent 模式只挂在指定 DSH 主控作用域；执行子 Agent 的作用域不得继承主控工具。仅作为执行器时，无须为每个任务启动一份主控 MCP。
- 配置用可执行文件 + argv + cwd + 环境增量，禁止拼 shell 字符串。日志输出到 stderr，stdout 仅走 MCP。凭据只作引用，不写入诊断。
- MCP 协议版本由目标 DSH 官方 SDK 协商并记录，不固定写死“最新版本”。旧版 initialize/initialized 流程和新版目录订阅机制都交给 SDK；按协商结果刷新工具。
- DSH 源码文档说明 stdio 协商可能先启动临时探测进程，再启动真实进程。入口必须允许探测进程无业务绑定、可退出；不能因看到两个不同用途 PID 就误判重复主控，也不能在 import/握手时自动派发。
- 生命周期状态至少为 `disabled / starting / ready / degraded / reconnecting / stopping / stopped / blocked`，同时暴露 negotiated_protocol、工具目录 revision、最近成功时间、失败原因与重连次数。
- 用 DSH 自带重连策略作为唯一自动重连控制器。集成层只触发显式操作，避免 SDK 与外层同时指数重试。连接恢复后对账原请求；业务结果未知的写调用不能自动重发。
- 停止时先停新调用、关闭客户端/输入、等待自有进程退出。只能对已核验启动时间与归属的自有进程做有界清理；不得按进程名批量终止。
- Codex/Cursor 的静态工具缓存可能需要宿主重连；可以提示或申请宿主适配器执行，必须等待 ACK。现有 runtime_tools/runtime_call 是固定兼容入口，不等于静态目录已经刷新。
- 管理动作本身应有独立的执行通道：不能为了完成一个 `mcp.reconnect` 调用先断开承载该回执的 MCP 管道。先持久化操作 ID，通过控制面查询结果。

## 4. 架构与传输约定

### 4.1 保留已有执行通道

以下均为**现有**，继续兼容：

| 路径 / 工具 | 用途 |
|---|---|
| `.conductor/dsh/presence.json` | 插件心跳、会话、冷却与修订；当前心跳新鲜阈值 10 秒 |
| `<attempt>.request.json` → `.running.json` | 原子认领一次原生执行 |
| `<attempt>.state.json` / `.cancel` / `.error.log` | 执行事实、取消信号与原始错误 |
| `.conductor/approval-bridge.json` | 发现当前桌面审批服务及插件角色令牌，v1 |
| `conductor_dsh_configure` | 保存项目 DSH 会话、provider、model、可选 effort |
| `conductor_config_reload / conductor_restart` | 安全配置刷新 / supervisor 业务 worker 重启 |
| `conductor_runtime_tools / conductor_runtime_call` | 获取最新业务 schema / 按该 schema 调用 |

任务文件 v1 不加入统一消息信封，TaskEnvelope/Delivery 也不增加下面的控制面字段。新增目录、生命周期等使用独立控制面。

现有 request v1 的完整结构示例（prompt 由 Conductor 生成，不让插件重新规划）：

```json
{
  "version": 1,
  "attempt_id": "task-example-a1",
  "cwd": "E:\\AI\\agent bridge\\.conductor\\worktrees\\task-example-a1",
  "prompt": "CONDUCTOR_GENERATED_TASK_PROMPT",
  "parent_session_id": "session-native-dsh-parent",
  "provider": "agent2",
  "model": "ds-4.1-f",
  "execution_options": {"reasoning_effort": null}
}
```

现有 `.state.json` 由插件发布，核心根据它更新执行事实。`status` 为 working/blocked/completed/failed/cancelled/unknown；同时记录 attempt_id、owner、plugin_revision、updated_at、drained。运行时还有 native_session_id、provider/model、effective_options、native_tool_calls/native_tool_results、native_retries、native_progress，以及 pending_approval_ids/pending_approvals。失败时附 failure_class/classifier_revision/error/error_path/retry_after/retry_at。可选字段是否出现以当前实现为准；终态必须在原生 dispose 完成后发布，无法确认时仍为 unknown、drained=false，不以最后一次工作心跳假装终态。

### 4.2 新增本地控制面

**推荐新增** headless 可用的 bridge control service：复用 Conductor 核心与授权，不依赖 Qt 窗口存活。GUI 只是客户端，关闭 GUI 不应切断目录、执行观察或审批服务。第一阶段若仍只能由 desktop 承载，应明确显示此限制，不能声称已经 headless。

DSH 插件主动连本机控制面并长轮询命令；不要求 DSH 再监听一个公开端口。任务执行仍走已有 mailbox，避免并行引入第二条可派发通道。

建议新增发现文件 `.conductor/bridge-control.json`，**不得替换现有审批发现文件的 v1 内容**：

```json
{
  "version": 1,
  "instance_id": "control-instance-example",
  "pid": 12345,
  "base_url": "http://127.0.0.1:39001",
  "api_version": "bridge-control/1",
  "project_id": "project-example",
  "plugin_token": "REDACTED_PLUGIN_TOKEN",
  "expires_at": 1792886400
}
```

示例 ID、端口、版本、修订与时间均为模板，不是现场可用值。时间统一为 UTC Unix 秒，可带小数；超时字段显式带 `_seconds` 或 `_ms`。发现文件只交付该项目插件权限，不包含人工令牌、provider token 或所有项目通用令牌。

连接规则：Bearer token、JSON UTF-8、仅 loopback、拒绝跨源写入；不得跟随 HTTP 重定向。沿用现有 Host/Origin 检查，不把文件令牌描述为同用户恶意进程之间的 OS 安全隔离。令牌轮换后重新发现并续同一操作 ID，不重发模型动作。注册校验原有项目 owner.lock/本 profile 所有权，令牌持有不允许抢占已有消费者。

### 4.3 新增 HTTP 接口

下表定义控制面接口；当前服务端实现见文件开头的实现核对。Conductor 负责服务端；插件负责对应客户端、采集和命令执行器。

| 方法与路径 | 调用方 / 权限 | 请求与结果 |
|---|---|---|
| `POST /api/bridge/v1/register` | 插件 | 注册 profile/实例、协议与能力；返回 connection_id、协商能力、心跳周期 |
| `POST /api/bridge/v1/snapshots` | 已注册插件 | 原子发布 session/model/MCP 完整快照及健康；返回服务端已接收的 revision |
| `POST /api/bridge/v1/events/batch` | 已注册插件 | 持久事件批次；返回连续 ack_seq 与缺口，不负责派发 |
| `GET /api/bridge/v1/commands?connection_id=...&after_seq=...&wait_seconds=20` | 插件 | 拉取属于本实例的持久命令；不消费其他 profile 的命令 |
| `POST /api/bridge/v1/commands/{command_id}/result` | 命令目标插件 | 报 received/running/succeeded/failed/unknown 及结构化结果；幂等 |
| `GET /api/bridge/v1/health` | 项目读权限 | 分层健康、快照新鲜度、故障与版本 |
| `GET /api/bridge/v1/models?profile_id=...` | 项目读权限 | 缓存目录、revision、新鲜度；GET 不触发 provider 调用 |
| `GET /api/bridge/v1/sessions?profile_id=...` | 项目读权限 | 项目内会话及角色、可绑定性、阻塞原因 |
| `GET /api/bridge/v1/mcp` | 项目读权限 | DSH 内自有连接 + 已注册外部连接的管理能力与实际状态 |
| `POST /api/bridge/v1/operations` | 人工管理权限 / 有授权的所属父主控 | 请求目录刷新、MCP 管理等；返回 operation_id 和 pending/完成状态 |
| `GET /api/bridge/v1/operations/{operation_id}` | 项目读权限 | 查询动作进度与原始结果；网络超时后用它对账 |
| `POST /api/bridge/v1/routes` | 人工管理权限 / 有授权的所属父主控 | CAS 保存项目未来默认路由；调用核心 configure，不直接改文件 |

插件令牌允许 register/snapshots/events/commands 回执及必要只读，不允许 routes、人工 approvals/decide 或产生管理命令。GUI 使用私有人工通道；父主控通过 MCP 身份/所有权检查。不能把控制面插件 token 传给模型工具。

原审批接口继续使用原服务、原角色与原格式：`GET /api/approval/context`、`GET /api/approval`、`POST /api/approvals/request`、`POST /api/approvals/ack`、人工 `POST /api/approvals/decide`。若控制面未来承载它们，需要兼容发布原发现文件并保留权限检查。

### 4.4 新增 MCP 业务入口

这些是**建议名称，不是已可调用工具**。参数和结果 schema 后续必须进入核心注册表与 runtime_tools，不能只写在插件说明里。

| 工具 | 必需参数 | 行为 |
|---|---|---|
| `conductor_dsh_models` | 可选 profile_id | 读取当前项目目录与新鲜度，不推理 |
| `conductor_dsh_sessions` | 可选 profile_id | 列出当前项目真实会话与可绑定原因 |
| `conductor_bridge_health` | 无 | 分层健康与版本 |
| `conductor_bridge_operation` | request_id、type、target、expected_revision、parameters | 管理操作；复用下节 operation 合同与角色校验 |
| `conductor_bridge_operation_get` | operation_id | 对账原动作，不新建动作 |

保存路由继续使用现有 `conductor_dsh_configure`；其已有参数示例：

```json
{
  "session_id": "session-native-dsh-parent",
  "provider": "agent2",
  "model": "ds-4.1-f",
  "reasoning_effort": null
}
```

CAS、目录来源校验需要扩展其 schema 或新增核心方法，目前不得直接给该现有调用加入 expected_revision/profile_id。HTTP routes 与后续 MCP 扩展必须共享同一实现，防止 GUI 绕过核心守卫。

## 5. 消息格式与一致性

### 5.1 公共控制面信封

适用 register、snapshot、event batch、operation 与命令回执的 HTTP body；GET 不带 body。这是集成控制协议，不是 MCP JSON-RPC 的替代层。

```json
{
  "protocol": "conductor-dsh-control",
  "version": 1,
  "message_id": "message-example-uuid",
  "request_id": "operation-example-uuid",
  "project_id": "project-example",
  "profile_id": "profile-example",
  "plugin_instance_id": "plugin-activation-example",
  "connection_id": "connection-example",
  "sent_at": 1792880000,
  "type": "catalog.snapshot",
  "payload": {}
}
```

- register 的 connection_id 为 null；GUI/父控操作的 plugin_instance_id、connection_id 可为 null，其调用身份由认证与核心解析。project_id 必须与服务绑定项目相同。
- message_id 标识一次投递；request_id 标识同一逻辑动作的幂等键。结果不明时复用 request_id 查询/提交完全相同内容，不生成新 ID 试探。
- 同 request_id、同身份范围和规范化内容返回原结果；内容改变返回冲突。服务端持久化去重与操作记录，不能只在内存保留。
- 固定字段不接受未知值；扩展仅放入已协商能力对应的 payload schema。每种 type 的 JSON Schema 应维护在核心 schemas 中，再生成双方校验器，避免 JS/Python 手写合同漂移。
- 普通控制 body 建议上限 64 KiB；目录/snapshot 与事件批次上限各 1 MiB，单批至多 100 个事件。超过上限返回 413；完整目录可按 snapshot_id 分页暂存，最后校验 content hash 才原子提交，不能暴露半目录。

### 5.2 注册与心跳

register payload：

```json
{
  "plugin": {"name": "conductor-dsh", "version": "NEXT_VERSION", "revision": "sha256-example"},
  "dsh": {"version": "reported-native-version", "profile_id": "profile-example"},
  "supported_versions": [1],
  "capabilities": ["sessions.v1", "models.v1", "execution.mailbox.v1", "approvals.v1", "mcp.lifecycle.v1"],
  "mode": "executor",
  "project_path": "E:\\AI\\agent bridge",
  "owner": {"pid": 12345, "process_started_at": 1792880000, "lock_owner": "existing-owner-id"}
}
```

注册结果返回 `connection_id / accepted_version / accepted_capabilities / heartbeat_seconds / stale_after_seconds / server_instance_id`。默认建议 2 秒心跳、10 秒 stale，与当前观察阈值一致；不以 stale 推断执行排空。

`mode` 为 executor/controller/hybrid。hybrid 必须显式指定哪些 DSH session 可作主控，不能给所有会话全局挂载主控 MCP。能力列表表示实际可执行且已协商的模块，不得仅因安装了文件就宣称 approvals.v1 已完整可用。

heartbeat 作为事件报告当前 owner、活动 attempt、待审批数量与最近快照 revision。模型目录无需随每次心跳重复发送。服务端用接收时间判断在线，sent_at 只用于诊断时钟偏差。

### 5.3 模型目录快照

catalog.snapshot payload：

```json
{
  "catalog_revision": "sha256-canonical-directory-example",
  "generated_at": 1792880000,
  "expires_at": 1792880300,
  "complete": true,
  "providers": [{
    "provider_id": "agent2",
    "display_name": "Agent 2",
    "enabled": true,
    "auth_state": "unknown",
    "source": "dsh-runtime",
    "error": null,
    "models": [{
      "model_id": "ds-4.1-f",
      "display_name": "DS 4.1 F",
      "enabled": true,
      "selectable": true,
      "capabilities": {
        "context_window": null,
        "max_output_tokens": null,
        "input_modalities": null,
        "tools": null,
        "reasoning_efforts": null
      },
      "capability_source": "dsh-runtime",
      "health": {"state": "unknown", "failure_class": null, "retry_at": null, "last_observed_at": null}
    }]
  }]
}
```

`auth_state`：ready/required/unknown；`health.state`：unknown/healthy/cooling_down/unavailable。ready 仅表示 DSH 明确确认了配置/凭据状态，不等于刚做过成功推理。selectable 表示本地路由可被选择；派发仍需实时预检，冷却单独显示。

能力字段 null 表示未知；reasoning_efforts 为 [] 表示目录明确声明不支持可选 effort。未知时不允许声明一个新的 effort，但允许选择“不声明”。目录修订由内容计算，不因采集时间或心跳变化而变化；路由冷却使用独立健康事件更新。

单 provider 获取失败时保留其最后成功目录并标过期/错误，complete=false；其他 provider 的成功项仍可见。删除模型必须来自该 provider 的成功完整快照，不能把超时当成模型被删除。

### 5.4 会话快照与树状关系

sessions.snapshot payload：

```json
{
  "revision": "sessions-content-revision",
  "sessions": [{
    "session_id": "session-native-dsh-parent",
    "native_parent_session_id": null,
    "project_path": "E:\\AI\\agent bridge",
    "cwd": "E:\\AI\\agent bridge",
    "role": "execution_parent",
    "state": "idle",
    "bindable": true,
    "blocked_reason": null,
    "active_attempt_ids": []
  }]
}
```

role：controller/execution_parent/execution_child/other；state：idle/working/awaiting_approval/unknown/closed。由原生事实和插件自有映射判断，无法确定为 other/unknown；原始对话标题不能决定角色。

Conductor 树按**主控 → profile/Harness 下绑定的执行 session → 任务**呈现。任务执行子会话与 attempt 留在任务详情，不额外增加可折叠 Agent 层。多 profile 的相同 session ID 不合并；不能把 session 数、attempt 数、任务数混用。

### 5.5 路由保存与冻结

新增 HTTP routes payload：

```json
{
  "scope": "project_future_attempts",
  "expected_configuration_revision": "current-effective-revision",
  "expected_catalog_revision": "sha256-canonical-directory-example",
  "profile_id": "profile-example",
  "parent_session_id": "session-native-dsh-parent",
  "provider": "agent2",
  "model": "ds-4.1-f",
  "execution_options": {"reasoning_effort": null}
}
```

核心事务内校验当前所有权、目录/profile/session、两项 revision 和活动守卫，再保存。响应至少包含 persisted_revision、effective_revision、selected_route、validation、applies_to=future_attempts；不把保存写成已运行成功。

新的 attempt 冻结 profile、执行父会话、provider/model、execution_options、configuration_revision、catalog_revision。后续目录移除/配置变化不回写旧 attempt；只影响下次显式恢复或派发。P0 不支持的 profile 冻结字段需先迁移核心 schema/ledger，不能单改插件文件格式。

### 5.6 管理操作、命令与回执

operations payload：

```json
{
  "type": "mcp.refresh_tools",
  "target": {"host": "dsh", "profile_id": "profile-example", "connection_key": "conductor-parent-scope"},
  "expected_revision": "current-connection-revision",
  "parameters": {}
}
```

P0 operation type：catalog.refresh、mcp.status、mcp.ensure、mcp.refresh_tools、mcp.reconnect、mcp.stop、runtime.restart、plugin.prepare_reload。每种 type 使用独立 parameters schema；catalog.refresh 指明 provider_ids 与 allow_provider_network，其他操作的空参数必须为 {}。不接受任意 shell/JS/script 命令。

- mcp.ensure 只幂等确保已保存且获授权的配置存在；mcp.stop/reconnect 只作用自有连接。外部 host 没有管理适配器则返回 external_host_action_required，不伪造成功。
- runtime.restart 由核心现有 supervisor 机制执行，不经插件递归调用；不允许改变项目/主控身份。plugin.prepare_reload 只进入排空检查，不能凭收到命令就卸载自己。
- 操作状态为 accepted/running/succeeded/failed/unknown/blocked，accepted 仅表示持久化接收。重复收到同 command_id 返回原处理状态；未知副作用先查真实连接或进程归属，不自动再启动。
- 下发命令含 command_id、command_seq、operation_id、target_plugin_instance_id、expected_revision、expires_at、type、parameters；poll 游标按 connection_id 绑定。旧实例命令不直接转发新实例，核心对账后明确重绑定同一 operation。

命令回执 payload：

```json
{
  "command_id": "command-example",
  "operation_id": "operation-example",
  "status": "succeeded",
  "observed_revision": "new-connection-revision",
  "result": {
    "connection_state": "ready",
    "negotiated_protocol": "SDK_NEGOTIATED_VERSION",
    "tools_revision": "sha256-tool-schema-list",
    "tool_count": 30,
    "discovery_completed": true
  },
  "error": null
}
```

上例数量为占位。真实 refresh_tools 成功需完成完整分页与 schema 校验；即使工具数相同，只要 schema 内容改变也必须改变 tools_revision。旧目录保留时应标 degraded/stale，不能把连接成功当成工具发现成功。

### 5.7 事件、可靠投递与错误

events.batch 的 payload 为 `{events:[...]}`；每项字段为 seq、event_id、occurred_at、type、entity、data。entity 标识 task_id/attempt_id/native_session_id/operation_id 中实际适用的关联，未知字段不填虚构值。

事件至少覆盖 plugin.heartbeat、catalog.changed、sessions.changed、attempt.observed、approval.observed、mcp.state_changed、route.health_changed、diagnostic.raised。执行权威状态仍由 mailbox/核心确定；重复事件只是幂等更新观察投影，不走一次新的状态迁移。

- seq 在每个 plugin_instance_id 的 outbox 内单调递增；服务端按项目/profile/instance/seq 去重并检测 event_id 内容冲突。
- 客户端先持久化再发，服务端持久化后才 ack 连续 ack_seq。发现缺口重传缺失段，不能只返回最大序号冒充全部收齐。
- 协议变更、实例丢失或 outbox 超限时发送完整快照并标明观测缺口。快照只能修复展示投影，不能抹去未 ack 的审批/命令结果或证明未知执行已排空。
- 限制 outbox 大小、日志大小及保留期；保留未完成审批/管理动作和未知执行的必要记录。满载时合并心跳/目录通知，禁止丢失关键回执后继续宣称健康。

统一控制面错误结果：

```json
{
  "ok": false,
  "request_id": "operation-example-uuid",
  "error": {
    "code": "revision_conflict",
    "message": "配置已变化，请重新读取后确认选择",
    "source": "conductor",
    "retryable": false,
    "retry_at": null,
    "details": {"expected_revision": "old", "actual_revision": "new"}
  }
}
```

错误至少包括 invalid_args、unauthorized、not_owner、unsupported_version、capability_unavailable、binding_conflict、revision_conflict、catalog_stale、route_not_found、unsupported_option、model_cooling_down、project_busy、approval_binding、operation_unknown、external_host_action_required、plugin_offline。HTTP 分别使用 400/401/403/409/413/422/429/503；业务失败不能包装为 200+success。已有审批接口保持既有错误格式，由客户端适配，不能强行改成新信封。

retryable 只描述这个控制请求是否适合重试读取/投递，不授予模型任务重试额度。上游执行错误保留现有 failure_class、classifier_revision、原始证据引用、工具计数和 drained。普通 403 不推断为凭据失效；限流按精确 provider/model 与上游 reset_at 退避，不影响其他路由。

## 6. 生命周期与恢复顺序

### 正常启动

1. 检查宿主 API/模块版本与已安装副本修订；加载一份插件配置。
2. 发现项目，取得该项目消费者锁，发布兼容 presence；连接可用的控制面。
3. 注册能力，发布目录/会话/MCP 初始快照；完成能力协商后启用对应模块。
4. 对账 running/审批/自有连接，再认领新任务。恢复观察不等于重发模型请求。
5. 需要 DSH 主控模式时，仅在被指定的主控作用域确保 MCP 连接；executor 模式不自动挂载。

### Conductor 重启或 GUI 关闭

原生执行继续；插件保留原句柄、outbox、审批 ID 与取消 signal。控制面暂不可达时保持本地状态并有界退避；新的控制台实例出现后重新注册与对账。待审批动作不得因断连放行。GUI 关闭与关闭 headless 服务应是不同动作。

### 升级、卸载与 DSH 退出

升级前停止认领并列出所有已绑定项目的活动/unknown/待审批尝试。默认延迟升级，保留旧插件运行；只有显式取消并排空或经过验证的原生接管流程完成后才卸载。当前实现停止插件会取消活动子任务，升级路径必须明确提示并改善此行为，不能宣称 HMR 无损。

正常退出先发布 stopping，再完成自有 handle/连接的清理与最终事实。DSH 被强制结束时可能无法证明排空，下一次启动按 unknown 对账，不补写伪造成功。卸载只撤销本插件创建的 bundle、配置块、MCP 作用域与自身文件，保留业务账本、原生会话与用户其他插件。

## 7. 设置、诊断与安装交付

单插件设置至少提供：启用/停用、已发现项目、绑定 profile/session、模型目录状态、审批模式、DSH MCP 角色、连接状态、刷新/安全重启/诊断导出。Conductor 桌面消费同一核心数据，不再单独维护一套模型或连接配置。

建议下一版插件配置如下；**这不是现有 Config schema，不能直接粘贴到当前安装版**。旧 project/autoDiscover/maxActive 的兼容迁移由插件完成；项目模型选择仍保存到 Conductor，不在此复制一份。

```json
{
  "schemaVersion": 1,
  "autoDiscover": true,
  "maxActive": 4,
  "mode": "executor",
  "runtime": {"installation_ref": "user-selected-local-install", "autoStartOwnedControlService": true},
  "catalog": {"refreshIntervalSeconds": 300, "allowProviderNetwork": false},
  "approval": {"mode": "bridge-only", "maxWaitSeconds": 900},
  "mcp": {"serverName": "conductor", "controllerSessionIds": []}
}
```

installation_ref 解析到已核验安装清单，不接受控制命令临时替换启动程序。仅在启用该启动选项、没有活跃服务且取得项目服务锁时启动自有 headless 服务；端口由系统分配，再原子发布发现文件。GUI/MCP/插件同时请求启动时只能产生一个服务 owner。approval.mode 可为 native-ui 或 bridge-only，迁移时保持原生现有行为；桥接模式必须明确启用且协商成功，不可达按 unavailable 处理，不自动变成允许或并行本地审批。

展示以下独立健康项，不合并为一个绿色“连接正常”：

- 插件安装版本 / 实际加载 revision / 宿主 API 兼容性。
- 项目消费者锁 / 真实实例 owner / 心跳新鲜度。
- 原生父会话存在性 / cwd 归属 / 并发槽。
- 目录新鲜度 / 所选路由可解析 / 能力检查 / 路由冷却。
- 原生审批观察、answerer、桥接传输、原生 ACK 四个环节。
- 控制面、MCP 客户端、supervisor、业务 worker、工具目录和宿主缓存各层状态。
- requested/effective 路由、配置磁盘/生效 revision 与最后可确认事件。

安装包应包含版本 manifest、协议/schema 版本、兼容 DSH 范围、模块 capabilities、文件校验值与变更说明。升级前检查运行副本、发布副本和源码一致性，备份并保留回滚信息；存在未知执行时拒绝覆盖。profile 中只更新自己拥有的配置块，不改 provider 凭据或其他 MCP。

诊断导出包含版本/修订、脱敏目录、状态、关联 ID、错误分类与本地证据引用；默认不导出 API key、令牌、完整 prompt、模型响应、工具参数/结果或审批完整命令。人工查看审批动作所需的完整内容仅在受权审批页面展示，不进入普通心跳/目录。

## 8. 双方实现分工与交付顺序

兼容与迁移顺序：先发布支持新控制面的 Conductor，再升级插件，最后启用新 GUI/宿主入口。协商不到共同版本则只保留双方明确支持的旧能力并显示降级，禁止把目录、原生审批 answerer 或 MCP 管理标成已就绪。legacy mailbox/审批 v1 在迁移期继续可用；未支持的新字段不得写进旧文件。控制面版本、插件包版本和实际加载 revision 分别报告，不互相替代。

单插件安装不要求重写 DSH 的 Python/Node 环境。设置中引用 Conductor 安装清单中的绝对 Python/launcher 路径、argv 与源码/发行位置；缺少运行时报告 runtime_missing，由用户指定已安装位置或使用正式发行包的离线安装流程。不要从模型返回或命令 payload 接受任意可执行路径，不静默联网下载运行时。启动/停止只管理自己创建并登记的运行实例；现有外部服务只能连接或请求管理，不能因为未由本插件创建就结束它。

| 阶段 | DSH 插件侧 | Conductor 侧 | 完成标准 |
|---|---|---|---|
| P0-A 目录与绑定 | 版本/实例身份、真实会话与模型目录、能力来源、兼容 presence | 控制服务与发现、版本协商、缓存 API、桌面选择、CAS 配置/冻结扩展 | 不推理即可列举并明确选择；实际请求头与选择一致 |
| P0-B 审批闭环 | asked 关联、唯一 answerer、等待/取消、decided ACK | 复用审批账本/GUI/父聊天；保证无需 GUI 的承载或明示限制 | 同一请求在任一人工入口决定，原生执行一次且回执匹配 |
| P0-C 生命周期 | 自有 DSH MCP 作用域、SDK 刷新、管理回执、升级排空 | operations/commands、supervisor 状态、工具修订、外部宿主适配器 | 可区分并验证四类重载，不误终止执行或虚报外部宿主已重连 |
| P0-D 恢复诊断 | outbox、重启对账、unknown 保留、脱敏导出 | 去重/ACK、缺口检测、统一健康投影、审计 | 断连/崩溃恢复后同一 attempt 不会重复派发 |
| P1 可选增强 | 更完整宿主事件与用量事实 | 单任务/恢复路由覆盖、能力化宿主通知、更细账户配额 | 单独扩展 schema 与验收；不阻塞 P0 |

不将 provider 切换、额外模型重试、增加预算或清除 unknown 打包成“一键修复”。每项操作走已有核心权限与审计，显示实际阻断原因。

## 9. 验收矩阵与合同维护

本节是待实施验收要求，**本次仅编写规格，没有执行下列测试或调用真实模型**。沿用 [TESTING.md](TESTING.md) 的维护入口；不要为本规格另建一套临时 runner。

| 场景 | 必须观察到的结果 | 优先维护入口 |
|---|---|---|
| 同名模型在两个 provider / 两个 profile | 精确路由分开；ID 不被展示名替换 | test_adapters、test_panel、现有插件 Node suite |
| 目录部分失败、目录过期、移除模型、分页失败 | 保留可解释的成功/旧目录；无半目录或静默回退 | 同上；核心 schema 合同检查 |
| effort 缺省 / null / 支持值 / 不支持值 | 请求与实际 header 一致，不偷偷启用 high | test_adapters、desktop-plugin.test.mjs |
| 保存路由时配置/目录 revision 冲突 | CAS 拒绝；不改旧 attempt、不触发推理 | test_idempotency、test_multi_brain、test_panel |
| 活动/审批/unknown 与已排空失败 | 前者保护执行；后者可按既有守卫改变未来路由 | 既有状态机、恢复与多主控 suites |
| 工具调用长时间无返回 / wait 超时 | 显示真实进度与分层超时，不取消或重派 | 现有插件/适配器与 MCP suites |
| 429/reset_at、503繁忙、普通403 | 精确分类与路由冷却；不消耗质量整改额度 | 共享 failure-cases.json、test_adapters/插件 suite |
| 审批先问后绑定、同请求重复提交、双入口竞争 | 唯一动作/决定，原生只执行一次 | test_approvals、test_panel、现有插件 suite |
| 审批中断连、超时后迟到允许、取消 | 同 ID 恢复查询；过期/取消绝不放行 | 同上 + 受控原生审批联调 |
| DSH 内 MCP 重连、相同工具数但 schema 改变 | 自有作用域清理；tools_revision 更新且真实调用成功 | test_mcp_stdio、既有 DSH MCP 客户端套件 |
| 外部宿主目录未刷新 | 显示 awaiting-host；固定 runtime 兼容入口仍可解释状态 | test_mcp_stdio + 实际宿主只读工具发现 |
| supervisor 重启、stdio 探测双进程、结果未知写调用 | 身份不变；无重复副作用、不误杀原生执行 | test_mcp_stdio、test_idempotency |
| 多项目 / 第二 profile / 消息乱序重复 / 崩溃 | 不争抢锁、不跨项目、连续 ACK、未知占位保留 | test_adapters、既有插件/HTTP suites |
| 无 GUI / GUI 关闭 / 有活动执行的升级卸载 | headless 能力如实；执行与审批不被悄悄清空 | panel/MCP suites、桌面 smoke、受控原生联调 |

最终分别提供：源码/合同检查结果、隔离测试结果、实际加载插件 revision、原生会话/请求头/工具/审批证据、可见 GUI 操作结果。测试模拟通过不得代替真实 DSH 审批和模型选择验收。

## 10. 实现依据与源码入口

本仓库当前工作区：

- [原生执行插件](../plugins/conductor-dsh/src/index.js)、[插件 README](../plugins/conductor-dsh/README.md)、[审批客户端](../plugins/conductor-dsh/approval-client.mjs)。
- [DSH 适配器](../conductor/adapters/dsh_desktop.py)、[配置](../conductor/config.py)、[MCP 注册与路由设置](../conductor/mcp_server.py)。
- [stdio supervisor](../conductor/mcp_supervisor.py)、[宿主重载](../conductor/mcp_reload.py)、[桌面与审批 HTTP](../conductor/panel.py)、[安装器](../scripts/install-dsh-plugin.mjs)。
- [审批协议](APPROVAL_BRIDGE.md)、[Agent 交付协议](AGENT_PROTOCOL.md)、[架构](ARCHITECTURE.md)、[验收说明](TESTING.md)。

本机 DSH 源码核对位置为 `D:/Datas/Programs/PGFile/DeepseekStudio/dsh-0.2.0-rc2/`；这是本机源码快照，不保证另一台机器或实际安装 profile 的 API 完全相同：

- `packages/llm/llm/src/index.ts`：LlmRuntime.listProviders / listModels。
- `packages/mcp/mcp-client/src/index.ts` 与 `README.zh.md`：每服务一个客户端、命名空间、作用域释放、SDK 协商/探测进程、目录更新和重连配置。
- `docs/subsystems/mcp.zh.md`：MCP 作用域、旧版通知/现代订阅与目录失败语义。
- 原生审批版本差异及已验证接入点以本仓库 APPROVAL_BRIDGE.md 和目标安装版源码再核对；不要假定存在 `ctx.mcp`、MCP 热重载服务或一个尚未提供的原生重新附着 API。

MCP 的传输关闭与超时约束可参考[官方历史生命周期规范](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/2025-03-26/basic/lifecycle.mdx)。该链接用于兼容性背景，不作为“最新协议版本”声明；实施时使用目标 DSH SDK 的实际协商结果。
