# session-browser

DSH 插件：左侧栏「会话」入口 + 主面板「会话浏览器」，外加一个供本机 Conductor
Bridge **直连**的 HTTP 接口——Bridge 通过插件选中指定会话、把任务派发到该会话，
并跟踪每次尝试的事实。接口契约依据 `docs/DSH_PLUGIN_SPEC.md`、
`docs/SESSION_MIGRATION.md`、`docs/APPROVAL_BRIDGE.md`、`docs/AGENT_PROTOCOL.md`。

## 功能

### A. 会话浏览与选中（面板）

- **左侧栏入口**：`sidebar.panellist` 注册图标入口（order 50），点击由外壳经
  `ctx.layout.selectPanel('session-browser')` 打开主面板。
- **按工作区分组**：每个已注册工作区一张卡片（标题/路径/会话数）；固定会话排组内
  最前；无法归属的会话归入「未关联工作区」；空工作区也显示。
- **会话行**：标题（`displayTitle` 降级链）、ID（等宽、可复制）、运行/等待审批圆点、
  归档/固定/空会话/桥接中标记、相对更新时间（悬停见绝对时间）；点击即选中。
- **筛选**：标题 / ID / 路径 / 工作区名即时过滤。
- **打开会话**：经 `ctx.uiWorkspace.openSession(id)` 切换到该会话对话（与官方侧边栏
  会话树同一入口）；已归档会话禁用并说明原因。
- **角色与可绑定性**：详情卡显示 Host 判定的 role / state / bindable / blocked_reason
  （见 `sessions` 快照，契约同规格 §5.4）。

### B. 桥接会话绑定

- 选中可绑定会话后点「设为桥接会话」：Host 校验可绑定性（非子会话、未归档、有 cwd），
  记录绑定与**请求路由**（provider/model/reasoning_effort 可选），并写入发现文件。
- 绑定信息跨插件重启保留：重新激活时从发现文件读回并标记 `recovered`。
- 「解除桥接」清空绑定；发现文件同步刷新。

### C. 任务派发与尝试跟踪

- **派发**：在面板填写 attempt_id + 任务内容（投递方式 queue/steer）→ Host 侧：
  1. 写 `<attempt>.request.json`（独占创建，重复派发拒绝 `dispatch_unknown`）；
  2. 同一调用内改名 `<attempt>.running.json` 完成认领；
  3. 请求路由非空时先 `sessionController.selectModel`，**请求/实际路由不一致即在
      admitting 前失败**（`route_mismatch` / `route_not_found`），不隐藏降级；
  4. `sessionController.prompt`  admitted 为用户消息进入桥接会话；
  5. 发布 `<attempt>.state.json`（status/路由/drained/错误），1s 轮询跟踪到终态。
- **状态词表**（规格 §3.3/§4.1）：`working / cancelling / completed / failed /
  cancelled / unknown`；`drained=true` 仅在**观察到回合结束**后写入。
- **取消**：写 `<attempt>.cancel` + `sessionController.cancel`；回合结束观察到才置
  `cancelled`，否则保持 `unknown`。
- **重启恢复**：重新激活时把本插件 admitted 的 `.running.json` 报为 `unknown`
  （`drained=false`，保留占位），**绝不重派**。
- **审批观察**：`session/event` 的 `approval/asked`/`approval/decided` 进入/移出
  待审批集合，用于 `state: awaiting_approval` 与 `pending_approval_ids`；插件从不
  代为决定审批。

### D. 发现与心跳（Bridge 如何找到插件）

- 每个可发现的 Conductor 项目（含 `.conductor` 的工作区/会话 cwd，向上查找）发布
  `<project>/.conductor/dsh/session-browser.json`：`base_url`（DSH Web 原点）、
  `route`、`token`、`capabilities`、`bound`、`updated_at`/`expires_at`。
- 心跳 2s；Bridge 按既有 10s 新鲜度阈值判断在线（发现文件本身不算存活证据）。
- 停止时把本实例的描述符标记 `stopping`，不动其他实例的文件。

## Bridge 接口契约

传输：`POST <base_url>/api/session-browser`，`Authorization: Bearer <token>`
（token 仅存在于发现文件），`Content-Type: application/json`，体上限 1 MiB；
带 `Origin` 的跨源写拒绝。信封：`{ "method": string, "params": object }`；
响应 `{ "ok": true, "value": … }` 或
`{ "ok": false, "request_id": …, "error": { code, message, retryable, details } }`。
业务失败不用 200 包装；HTTP 状态：400 invalid_args / 403 unauthorized /
404 session_not_found·operation_unknown / 409 binding_conflict·dispatch_unknown /
413 / 503 plugin_offline·capability_unavailable。

| 方法 | params | 返回 |
|---|---|---|
| `hello` | — | 协议/版本、profile_id、plugin_instance_id、capabilities、base_url、bound、心跳参数 |
| `sessions` | — | `{revision, generated_at, workspaces[], sessions[]}`；session 行含 `session_id, native_parent_session_id, project_path, cwd, workspace_id, role, state, bindable, blocked_reason, active_attempt_ids, pending_approval_ids, title, updated_at, created_at, running, live, blank, archived, pinned, origin, format_status` |
| `select` | `{session_id, project_path?, provider?, model?, reasoning_effort?}` | `{ok, bound, session}`；不可绑定 → 409 |
| `unselect` | — | `{ok, previous}` |
| `dispatch` | `{attempt_id, prompt, session_id?, project_path?, provider?, model?, reasoning_effort?, mode?, request_id?}` | attempt 视图（status 起步 `working`，路由不一致则 `failed`） |
| `attempts` | — | `{attempts[], bound}` |
| `cancel` | `{attempt_id}` | attempt 视图（status → `cancelling`） |
| `status` | — | 分层健康：installation / binding / sessions / dispatch / presence（规格 §7） |
| `catalog` | — | `sessionController.modelCatalog()`（provider 分组模型与 effort） |

attempt 视图字段：`attempt_id, session_id, project_path, status, drained,
created_at, updated_at, requested_route, effective_route, native_session_id,
cancel_requested, error, recovered, note`。

## 架构与边界

| 半边 | 文件 | 职责 |
|---|---|---|
| Host | `index.js` + `bridge.js` + `sessions.js` + `binding.js` + `dispatch.js` + `presence.js` + `approvals.js` + `util.js` | 双传输（Bridge token 路由 / 面板 /api 路由）、会话快照、绑定、attempt 生命周期、发现与心跳、审批观察 |
| Client | `client.js` | 浏览/分组/选中/筛选/打开 + 绑定/派发/取消/尝试列表 |

**分工纪律**（规格 §1/§4.2，本插件遵守）：
- 插件**不做派发决策**：哪个任务、何时派发、路由是否可保存，由 Bridge 经其自身守卫
  决定后调用 `dispatch`；插件只校验可绑定性并报告事实。
- 插件**不保存第二套任务状态机**：attempt 事实落在既有 mailbox 契约文件
  （`.request.json`/`.running.json`/`.state.json`/`.cancel`/`.error.log`），
  Conductor 现有读者（poll/details/cancel）原样可用。
- 插件**不写 Conductor 账本**：绑定只记录在插件侧并随发现文件发布；Bridge 读回后
  经 `conductor_dsh_configure` / routes CAS 自行持久化。
- 执行子会话不继承主控工具；插件不复制模型凭据，诊断不含密钥。

**信任模型**：Bridge 路由只绑本机界面，token 随发现文件交付给同用户本地进程——
与 `approval-bridge.json` 的文件令牌同级，不是同用户恶意进程间的 OS 安全隔离。

**身份**：`profile_id` 按既有优先级取 `DSH_PROFILE_DIR` → `DSH_PROFILE` → 包安装路径
（Host 未注入环境变量时标记为 `install:<path>`，稳定且可诊断多 profile 冲突）；
`plugin_instance_id` 每次激活变化；`plugin_revision` 是运行时文件的内容哈希，
改代码即变，不用包版本冒充。

## 安装

```powershell
plugin_manager install_bundle(target = E:\AI\agent bridge\plugins\session-browser)
```

或在 profile `package.json` 加
`"@local/dsh-session-browser": "file:E:\\AI\\agent bridge\\plugins\\session-browser"`
后在 Plugins 页启用。源码为 file: 链接，改后刷新页面即生效（Host 半边改动需在
Plugins 页重启用该行或重启）。

## 已知边界

- `role=controller` 无法从 DSH 原生事实判定（需要 Conductor 主控身份），一律报
  `other`，不靠标题猜测。
- `state=awaiting_approval` 只覆盖本插件激活后观察到的 asked/decided 事件。
- 与 `conductor-dsh` 同时安装时，两者都会认领 mailbox：本插件只认领自己 admitted
  的 attempt（request 文件由同一次调用写完即认领），但**同一 profile 建议只启用一个
  执行器插件`，避免恢复路径重复 adopting。
- 目视渲染未在本会话验证（无浏览器控制）；接口已按契约实现并随附自检。
