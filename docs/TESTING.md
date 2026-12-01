# 测试与验收

Codex 配置热切换沿用 `tests/test_codex_executor_and_models.py`。桌面保存入口与 MCP 使用独立连接，在邮箱任务进行中切换模型，核对原请求、显式重载和下一次派发自动读取的新模型。

同一套件的主动探针测试使用已退出的本机子进程和滞留的执行文件，在没有 Agent 回报时验证后台采样和尝试收尾。stdio 集成测试覆盖绑定项目后自动启动探针。

桌面停止操作沿用 `tests/test_panel.py` 和 `tests/test_codex_executor_and_models.py`。交互式 Windows 桌面先运行 `scripts/build-desktop.ps1 -Deploy`，设置 `CONDUCTOR_TEST_NATIVE_STOP=1` 后运行 `pytest tests/test_panel.py -k agent_opens_desktop`，实际从 MCP 调用拉起 Qt 窗口、复用该窗口、点击停止按钮并核验测试 CLI 退出。常规测试关闭桌面自启并覆盖停止路由、过期尝试和执行进程树收尾。

## 工作台派发、尝试与审批跳转

复用原生 Qt 的 `--smoke-output` 入口，设置 `CONDUCTOR_SMOKE_WORKFLOW=1`，使用隔离项目并指定 `--smoke-close-ms 8000`。检查输出目录中的 `workflow.json` 各值均为 true。此模式在窗口内注入主控、两次尝试与多个审批请求，点击路由和审批按钮，覆盖延迟加载历史尝试、刷新筛选、空态、返回任务和恢复完整列表。同时覆盖新任务模板改选执行端与跨项目同名任务详情清理。离屏平台还会读取实际复制的模板。无需启动模型或提交审批。

真实项目切换可在同一桌面入口设置 CONDUCTOR_SMOKE_SWITCH_TO 为隔离项目 B 的绝对路径，从隔离项目 A 启动。两份账本各含任务 t1 和一次尝试 t1-a1，标题分别为 from-project-a、from-project-b。检查 project-switch.json 的源项目加载、切换时立即清空、目标项目回读三项结果。

## 2026-11-30 Codex 派发到真实 Cursor CLI

- 在 `.run-data/live/cursor-transcript-20261130/project` 的隔离账本，当前真实 Codex 聊天通过 Conductor MCP 把同一任务的两个尝试派发至已登录的 Windows Cursor CLI。主控核对首轮的 `PREVIEW 21` 并退回整改，第二轮独立复验 `RESULT 21` 后验收。
- `observations.jsonl` 记录首轮运行中的派发与回复。`native-a2/` 记录真实桌面收到第二轮派发、运行中回复与最终回报的各阶段。通过 `CONDUCTOR_SMOKE_TRANSCRIPT=task_id/attempt_id` 配合原有 `--smoke-output` 单独回开两个尝试，核对各自中间回复、最终回复和交付。
- `test_panel.py`、`test_antigravity_cursor_bridge.py` 和 `test_codex_executor_and_models.py` 共 **47 passed**，含 Cursor 文本分片与完整回复去重。

## 2026-11-30 MCP 注册入口合并

- 「Agent 接入」根据 MCP 注册目录展示全部可管理宿主。沿用 `--smoke-output`，原生 Release 构建成功，1500×940 和 960×760 各通过 33 项检查。新增断言覆盖独立入口合并、无会话证据宿主的开关，以及行内详情更新注册后保留回执。窗口使用隔离配置，烟测写入口使用模拟回执。截图位于 `.run-data/ui/0.2.1/agent-access-routing/mcp-consolidation-*`，`connections.png` 为接入页，`mcp.png` 为行内详情。
- 复用 `test_panel.py` 和 `test_antigravity_cursor_bridge.py` 的 MCP 与插件管理检查，定向运行 **5 passed**。确认注册目录与支持的宿主集合一致，三种宿主均可注册、移除并保留原配置备份，另覆盖本地握手与 DSH Profile 插件管理。

## 2026-11-30 Agent 接入滑块

- 沿用 Qt `--smoke-output` 与连接页检查。Release 构建通过，隔离配置下的 1500×940、960×760 窗口各通过 30 项检查。新增断言覆盖四个滑块、MCP 开关、所选 DSH Profile 开关及写入失败后的状态回读。Qt 烟测在模拟写接口中切换，宽窄窗截图位于 `.run-data/ui/0.2.1/agent-access-routing/switch-*`。
- 复用 `test_panel.py` 的插件管理检查和 `test_antigravity_cursor_bridge.py` 的 MCP 管理检查，定向运行 **5 passed**，覆盖隔离配置的写入、移除、恢复和活动任务检查。

## 2026-11-29 Agent 接入与转发路由

- 复用 `test_panel`、`test_state_hub_and_diagnostics`、`test_codex_executor_and_models` 和 `test_fsm_integration_mock`。覆盖来自实际派发尝试的来源、执行器、历史父会话、Codex 模型选项与送达状态，以及项目版本不变时连接快照仍随响应返回。外部执行器使用测试夹具。
- 原生入口沿用 `scripts/build-desktop.ps1` 和 `--smoke-output`。对隔离项目检查 `connections.json`、`connections.png` 和 `routing.png`；Agent 接入操作复用模型配置、会话绑定及 MCP 管理。路由页随项目状态每约 1.8 秒读取，整页可见时任务详情另外每 3 秒读取，已打开的会话详情随连接快照更新。
- 验证工作区为 `E:/AI/agent bridge`，HEAD `8f084fc` 加工作区未提交改动。上述四套件定向运行 **95 passed**，补充的路由回执与历史绑定断言已分别复跑通过。Release 构建成功。隔离项目的 1500×940 和 960×760 窗口各通过 25 项连接检查，包含弹出的会话详情更新。截图与检查输出位于 `.run-data/ui/0.2.1/agent-access-routing/`。真实 Harness 转发及模型用量未做实机验证。

## 2026-11-07 conductor-dsh 控制面全链路互通

- 工作区 `E:/AI/agent bridge`，HEAD `8f084fc` 加本会话开始前的未提交改动。只维护控制面两端
  （`conductor/bridge_control.py`、`plugins/conductor-dsh/src/control.js`、`index.js`、`tools.js`、
  `operations.js`、`executor.js`）及既有套件，无新 runner、依赖或真实 profile 操作。
- 根因不是单点：旧插件的 outbox 没有激活命名空间、没有 sent/缺口语义，快照只在 revision 变化时
  发布，服务换端口/令牌后不会重新注册；回执把操作账本词（`accepted`/`blocked`）直接发给只接受
  `received/running/succeeded/failed/unknown` 的服务端，真实命令因此停在 `accepted`。同时工具参数
  仍是作者简写而非 Host 校验的原始 JSON schema，`expected_revision: null` 被当成非法字符串。
- 插件端整改：
  1. `Outbox` 所有公开变更串行化并在写盘失败时回滚；同激活持久化 `plugin_instance_id`，新激活
     保留未确认事件并从 1 重新编号；仅合并 heartbeat/catalog.changed/sessions.changed，receipt
     类事件永不合并；只在没有可能已投递的事件时压缩/重编号；`takeBatch` 在同一变更里选中并标记
     `sent`，响应丢失后用同 seq/event_id 重试；`noteGap` 只丢弃服务端已确认的前缀。
  2. 新增 `SnapshotCadence`：会话 revision 未变也在协商 stale 窗口前续发；目录按 payload 签名
     （含 `generated_at/expires_at`）发布并在 30 秒内有界续发；服务重启后 `reset()` 强制重发。
  3. `ControlClient` 在发现文件出现不同 instance/base_url/token 或旧端点失败时清空连接、标记
     `reconnectRequested`，以 `control_unavailable` 且 `details.rediscovery=true` 要求重新注册；
     注册成功后从 1 续发同一 outbox，不重派任何原生任务。
  4. `receiptStatus` 在发送前把操作账本词映射为服务端词表；`tools.js` 生成标准对象 schema；
     `validateOperation` 把省略与 `null` 归一为同一无 CAS 请求；`Executor.sessionsSnapshot`
     只收本项目与自有 worktree 的会话，活动 attempt 归属到实际持有它的会话。
- Conductor 端整改：`bridge_control.py` 在接受回执时识别旧插件词表
  （`accepted→received`、`completed→succeeded`、`blocked/cancelled→failed`），在计算幂等摘要前
  归一，响应与持久化只写规范词；未知状态仍 400。这样旧安装无需先升级也不会卡在回执词表。
  新增 `test_legacy_plugin_receipt_vocabulary_is_normalized_at_the_boundary` 覆盖旧词、规范词重放、
  阻塞结果落库与未知词拒绝。
- 验证（全部为本地实际执行；未调用模型）：
  1. `node --test tests/desktop-plugin.test.mjs` →
     **24 passed、0 failed、1 skipped**。该入口需要允许 Node 测试 runner 与离线安装夹具创建
     管道子进程；受限文件沙箱会以 `spawn EPERM` 拒绝，不能把沙箱拒绝记作产品失败。
  2. `.venv/Scripts/python.exe -m pytest tests/test_bridge_control.py -q -p no:cacheprovider`
     → **29 passed**，含两个真实 Python 服务端 + 真实 `src/control.js` 子进程用例
     （控制面换端口/令牌后重发现注册、`accepted` 回执落库）。
  3. 统一门禁 `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider` →
     **254 passed、2 skipped**（171.09 秒）。该入口包含既有 kill/ACL 用例，本次以允许
     进程信号与 Windows ACL 的执行环境运行；结果不是模型执行或真实 DSH 验收。
     本机 Python 3.14 会把 `mode=0o700` 目录创建成连创建者都无法扫描的 ACL，跑门禁时沿用
     非产品 `sitecustomize.py` 仅把该模式换成 Windows 默认；不改产品代码、不改断言，临时
     目录已在验证后删除。
- 未执行：当前 DSH profile 未安装/启用 `conductor-dsh`（启用的是 `session-browser`），未重载
  运行插件、未做真实 DSH Host 上的命令回执或任务派发/审批；Node 生命周期仍是 mock Host。
  不能据本轮声明“已安装插件全链路实机通过”。

## 2026-11-06 连接页与会话桥接 UI/UX

- 继续在 HEAD `8f084fc` 加原有未提交改动的工作区维护。沿用原生 Qt、既有 `ConnectionView::runSmoke`
  和 `tests/conftest.py` 的工作台/原生会话共享夹具，无新套件、runner、依赖或真实聊天样本。
- 连接页增加可见状态、会话搜索及空状态，自动更新保留滚动位置；桥接表单明确两端角色，提供标题/ID 搜索、
  完整 ID 预览、显式选择、字段完整性校验、键盘顺序与分阶段反馈。未知结果只查询原操作，不重复提交。
- 新增表单检查先在旧实现构建运行，5 项预期失败；新实现的原生 Windows GUI smoke 为 **24 项布尔检查通过**，
  包括键盘顺序、错误恢复、未知结果锁定、同一操作查询和成功回执反馈。表单异步反馈使用边界夹具回执，
  会话发现及连接观察走真实 Python/HTTP；没有向真实后端提交桥接、调用模型、重载 DSH 或处理真实审批。
- 构建部署入口为 `scripts/build-desktop.ps1 -Deploy`，Release 成功。首次截图误选部署包未包含的 offscreen 插件，
  曾弹出 Qt 平台插件错误；SDK 的离屏插件虽可启动但字体渲染不适用。最终改用部署包的 `windows` 平台插件，
  无需额外插件路径即可启动。未改用户全局环境或安装依赖。
- 截图、JSON 与构建日志统一位于 `.run-data/ui/0.2.1/connection-ux/`：`before-native/` 为旧版，
  `after/` 为宽窗，`final/` 为部署版 1024×760 逻辑窗口、DPR 1.5；已目视检查连接页、桥接表单、未知反馈。
  `bridge-saved.png` 是夹具回执的界面反馈，不是真实 DSH 桥接成功证据。
- 统一项目门禁：`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.1/connection-ux-full`
  → **250 passed、2 skipped、3 failed**（153.10 秒）。仍为下节记录的插件生命周期、服务重新发现与回执互通三个入口，
  详细日志 `.run-data/tests/0.2.1/connection-ux-full.log`；不能据 UI smoke 通过宣布插件全链路已验收。

## 2026-11-06 Conductor 控制面内部优化

- 工作区 `E:/AI/agent bridge`，HEAD `8f084fc` 加原有未提交改动及本轮修改。
  本轮维护 `tests/test_bridge_control.py`，无新增套件、runner、依赖或真实 profile 操作。
- 覆盖入口：真实环回 HTTP → 面板控制面 → 同项目持久化状态 → 查询/命令队列。
  新增覆盖同实例能力刷新及游标保留、禁止更换 profile、坏事件批次不泄漏部分观察、
  排除过期实例但拒绝多个在线候选、显式连接/profile 一致性、能力缺失拒绝管理命令及重新协商后放行。
- RED：现有沙箱首先以 WinError 10013 阻止 HTTP；允许环回后两组新增用例分别 **5 failed**，
  均复现预期产品边界问题。修复后服务端最终入口：
  `.venv/Scripts/python.exe -m pytest tests/test_bridge_control.py -k 'not real_node_client' -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.1/control-optimization-core-final`
  → **26 passed、2 deselected**（17.91 秒）。两项跨语言客户端测试仍在完整门禁执行，未删除或放宽。
- 中间版本完整门禁 `control-optimization-full`：**245 passed、2 skipped、3 failed**（153.46 秒）。
  失败为 `test_desktop_plugin_lifecycle_in_mock_native_host`（内部 Node 为 11 passed、1 skipped、13 failed）、
  `test_real_node_client_recovers_a_restarted_control_plane_on_a_new_port` 和
  `test_real_node_client_completes_the_control_round_trip`。当前插件源码缺少既有测试要求的
  `SnapshotCadence`、`receiptStatus`、部分 Outbox API、会话关联及标准对象 schema；
  还存在重新发现和回执词汇互通缺口。本轮未修改这些插件运行源码，不能声明插件已完成全链路互通。
  完整失败详情保留在 `.run-data/tests/0.2.1/control-optimization-full.log`。
- 最终完整门禁使用相同 pytest 入口，basetemp 为
  `.run-data/tests/0.2.1/control-optimization-verified`，日志为相邻 `control-optimization-verified.log`；
  **250 passed、2 skipped、3 failed**（154.79 秒），仍为上述三个入口；没有新增失败入口。
- 未执行真实 DSH 重载、模型调用、人工审批、GUI 构建或真实会话迁移；未据历史通过记录宣布当前源码通过。

## 2026-11-01 插件管理与会话来源

- 沿用 `tests/test_panel.py`、`tests/test_adapters.py` 和 `tests/desktop-plugin.test.mjs`，无新套件。
  覆盖离线完整安装/更新、保留配置、移除异常恢复、进程中断后配置损坏恢复、未排空任务拒绝、
  human-only HTTP 管理，以及 session 与具体 attempt/Codex 派发来源关联。Node 同时验证注册工具使用标准对象 schema。
- 统一入口：`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.1/plugin-management-full`。
  环回 HTTP 需要允许本机网络的运行环境；不需要模型调用。Node 生命周期现有包装超时由 20 秒调整为 60 秒，实测约 23 秒。
- 初次受影响回归在沙箱中为 56 passed、1 skipped、7 failed：6 项 HTTP 被 WinError 10013 拦截，1 项 Node 包装超过原 20 秒限制。
  之后允许环回的独立 Node 回归为 23 passed、1 skipped；新增 schema 用例另行通过，五个工具经本地 DSH `assertSupportedJsonSchema` 校验通过。
- 产物均保留在现有 `.run-data/tests/0.2.1/` 与 `.run-data/desktop/`。真实 DSH 重载和模型执行未作为夹具测试结论。
- 允许环回的受影响 Python 套件：**66 passed、1 skipped**（49.24 秒）。首次全量为 206 passed、2 skipped、37 failed，
  根因为新派发来源代码调用 `_route` 漏传参数，已修正；失败日志保留在 `plugin-management-full.log`，最终复跑使用 `plugin-management-verified.log`。
- 修复后的统一完整门禁：**243 passed、2 skipped**（139.92 秒），使用上述统一命令并将 basetemp 改为 `plugin-management-verified`。
- Qt Release 构建及部署通过；隔离 GUI smoke 实际打开「插件管理」，截图 `plugin-ui/capture/plugins.png` 已检查。
  wheel 离线构建通过且校验包含 `src/tools.js` 与 `client.js` 等插件资源；首次沙箱 TEMP 构建被权限拦截，改用项目临时目录后成功。

## 2026-10-29 父控独立实装复验（0.2.1 / DSH 插件 0.3.0）

- 在真实 Conductor 前台使用会话选择弹层，手动选择并保存父会话
  `session-bcbb1460-39d1-4240-ac39-fc898678a3e9`，原生回读通过；窗口重启后选择保留。
  截图：`.run-data/tests/0.2.1/dsh-plugin-parent/manual-session-bridge-final.png`。
- DSH 在该父会话下执行开发 a1/a2/a3，父控独立复现并拒绝了 outbox 并发/批次竞态和
  `expected_revision` 协议问题，再通过正式整改派发收口。a3 原生工具 126 次，已排空、无待审批。
  路由始终为 `magpie / auto/deepseek-v4.1-flash / max`。
- 父控对最终源码复跑现有套件：Python `tests/test_bridge_control.py tests/test_panel.py`
  使用 `-k 'not transfer and not native_session_http'`，**45 passed、2 deselected**；Node 使用正向用例名
  白名单（含 `operation contract`，不含两项原生导入用例），**21 passed、0 failed、0 skipped**。
  精确命令和日志：`.run-data/tests/0.2.1/dsh-plugin-parent/a3-final/python.log`、`node.log`。
  父控未使用子端 Python 目录模式 shim；环回测试在允许本机 HTTP 的执行环境通过。
- 通过 DSH 插件页真实开关重载，运行态指纹与源码 20 个运行文件一致：
  `sha256:005e407f7079508a4a17ce879de52dcac2f450c25cfc528a7f58b5c1d7da8082`。
  新激活实例 `plugin-ae6c458b-59dd-4fab-93b4-f7f7863c2c84` 自动注册，outbox 无积压/缺口。
- 真实已安装插件控制面验收全部通过：主动心跳持续推进；空闲超过 10 秒时会话及模型快照仍新鲜；
  `mcp.status`、`catalog.refresh`、`plugin.prepare_reload` 返回真实成功回执；省略 revision 与显式
  null 重放得到同一 operation；真实服务换端口/令牌后同插件自动重新注册并恢复快照。
  不注入模拟插件事件、不改生产队列；完整证据：
  `.run-data/tests/0.2.1/dsh-plugin-parent/live-installed-plugin-acceptance.json`。
- 恢复真实 GUI 后重新观察到心跳与指定父会话；新版本原生任务
  `dsh-plugin-loaded-smoke-20261028-a1` 的子会话为
  `session-369a69aa-ca5a-412b-9e26-e1457d5222fe`，12 次实际工具调用、标准 JSON 交付且排空。
  父控独立确认随机内容 37 字节完全匹配，SHA-256 为
  `bbdd81044b1cd99bc6847b57fc6b53c9d47dd4d417736d346190772173c7bfc3`，交付 schema 复验通过。
  证据：`a3-final/smoke-proof.json` 和两个 `*-status.json`。
- 范围与限制：没有执行真实会话迁移。首轮 DSH 及父控一次错误的负向 Node 名称过滤，曾运行既有
  离线导入/transfer 单测；失败/偏差记录保留，最终正向过滤复验已排除这些用例。
  当前安装只作为执行器（`mcp.enabled=false`），成功的 `mcp.status` 不代表 DSH 主控 MCP 生命周期、
  真实提权审批或其他宿主重连已经验收。旧插件实例的 stale 连接保留为历史，不伪装为在线。

## 2026-10-28 DSH 插件桥接控制面 `expected_revision` 互通整改（0.2.1，a3）

基线仍为 HEAD `8f084fc` 加本会话未提交改动；本轮只处理复审发现的一项 major（控制协议
`expected_revision` 的 null/省略不一致），不迁移、不改 ACL/沙箱/凭据、不重载运行中的插件。

- 根因（先复现再改）：人工调用未观察 revision 时省略该字段，`conductor/bridge_control.py`
  的 `request.get()` 得到 `None`，把它作为 `expected_revision: null` 入队；插件
  `src/index.js` 的命令循环原样透传，而 `src/operations.js::validateOperation` 只接受
  `undefined|string`，于是普通 `mcp.status` 等命令以 `invalid_args: expected_revision must be a string`
  失败。复现脚本直接调用真实 `validateOperation`：修复前 `{"ok":false,...}`（`a3-prefix-repro.log`），
  修复后归一为 `expected_revision: null` 且不抛错（`a3-postfix-repro.log`）。
  真实证据：父会话 `.run-data/tests/0.2.1/dsh-plugin-parent/live-installed-plugin-invalid-script-args.json`
  的 `mcp.status` 操作记录 `status=failed, code=invalid_args`。
- 修复（只改协议边界）：
  1. `plugins/conductor-dsh/src/operations.js`：`null` 与省略都视为“未声明 CAS”，统一归一为
     `expected_revision: null`；数字等非字符串仍 `invalid_args`。
  2. `conductor/bridge_control.py`：在计算幂等 digest 前把 `null` 归一为省略，同 request_id 的两种写法
     重放原结果而不是 409；入队与 `_public_command` 只输出真实字符串 revision，不再发 null 占位；
     `null` 之外的非字符串仍 400。
- 回归（复用既有套件，无新 suite/runner）：
  - `tests/test_bridge_control.py` 新增
    `test_optional_expected_revision_treats_omitted_and_null_as_one_request`；既有真实双进程用例改为省略
    该字段，并让真实 Node 客户端用真实 `validateOperation` 校验服务端下发的命令，断言
    `operation_validation.ok=true`。
  - `tests/desktop-plugin.test.mjs` 新增 `operation contract treats an omitted or null expected_revision ...`。
- 命令与结果（真实日志在 `.run-data/tests/0.2.1/dsh-plugin-live/a3-*`）：
  1. `.venv\Scripts\python.exe -m pytest tests/test_bridge_control.py -q -p no:cacheprovider --tb=short --basetemp <TEMP>\dsh-a3\basetemp3`
     → **18 passed**（13.78 秒，含两个真实 Node 子进程用例）。
  2. `node --test-name-pattern='operation contract|control outbox|control snapshot cadence|control rediscovers|control heartbeat|control receipts' tests/desktop-plugin.test.mjs`
     → **11 passed、0 failed、0 skipped**（9.35 秒）。
- 真实服务只读核对（未伪造 heartbeat/state/验收）：控制面 pid 66740、`http://127.0.0.1:48243`、
  `api_version=bridge-control/1`；在线连接 `connection-6513b1c38c878604` 由 `events.batch` 更新，
  `last_heartbeat_at` 距采集 1.8 秒，`sessions.snapshot`/`catalog.snapshot` 新鲜，
  `configured_parent_session_id=session-bcbb1460-39d1-4240-ac39-fc898678a3e9`、`route_ready=true`；
  另有一条已过期旧实例连接 `connection-7acdf482f528f701`（如实计入 degraded）。
  证据：`a3-live-readonly.json`。当前安装副本 revision 仍为 `sha256:d31f21f0…`（修复前代码），
  因此**修复后的实机命令回执仍待父控排空后重载插件验证**；本轮未重载/卸载插件、未重启服务。
- 运行环境限制：本机 Python 3.14.9 会把 `mode=0o700` 目录创建成连创建者都无法扫描的 ACL，
  pytest 的 basetemp 因此 `WinError 5`；沿用非产品 `PYTHONPATH=<TEMP>\dsh-a3\shim` 的
  `sitecustomize.py` 仅把 0o700 换成 Windows 默认模式（不改产品代码、不改断言）。
  子进程仍不能写 `.run-data`，日志先落 `%TEMP%` 再由工作区文件工具写入。
- 未运行：会话迁移相关测试（明确排除）、真实模型调用、真实 GUI 验收、插件重载/卸载、控制面重启。

## 2026-10-28 DSH 插件桥接控制面收尾（0.2.1，a2 整改）

基线为 HEAD `8f084fc` 加本会话开始前已存在的未提交改动（`conductor/bridge_control.py`、`conductor/panel.py`、
`plugins/conductor-dsh/src/control.js`、`tests/test_bridge_control.py` 等全部保留）。沿用统一 pytest 入口与
`tests/desktop-plugin.test.mjs`，只把覆盖加进负责该能力的既有套件，无新 suite、runner、依赖或共享样本副本。

**迁移用例更正（a1 → a2）**：首轮 `node tests/desktop-plugin.test.mjs` 直跑确实包含了既有的
`native session import` 单测，`test_panel.py` 全选也包含了 `session_transfer` 单测；首轮文档写成“未运行迁移
相关测试”不准确。首轮没有执行真实会话迁移操作，那些只是既有离线/夹具单测。本轮按复审要求排除：
Node 使用 `--test-name-pattern`（不含 `native session import` 与可选原生模块检查），面板使用
`-k 'not transfer and not native_session_http'`。本轮未再运行这些迁移用例，也未修改迁移代码。

- 命令与结果（真实日志在 `.run-data/tests/0.2.1/dsh-plugin-live/a2-*`）：
  1. `.venv\Scripts\python.exe -m pytest tests/test_bridge_control.py -q -p no:cacheprovider --tb=short --basetemp <tmp>\basetemp`
     → **17 passed**（13.39 秒）。
  2. `.venv\Scripts\python.exe -m pytest tests/test_bridge_control.py tests/test_panel.py -k 'not transfer and not native_session_http' ...`
     → **44 passed、2 deselected**（29.21 秒）。
  3. `node --test-name-pattern='Python and native|native progress|control outbox|control snapshot cadence|control rediscovers|control heartbeat|control receipts|approval client|approval wait|offline installation|queued cancellation|global discovery|model busy|native mailbox' tests/desktop-plugin.test.mjs`
     → **19 passed、1 failed、0 skipped**（20 selected；21.2 秒）。唯一失败是既有的离线安装器用例：
     该用例通过 `spawnSync(..., {encoding:'utf8'})` 使用管道 stdio，本沙箱以 EPERM 拒绝，`status=null`；
     这是已记录的执行环境边界，不是产品断言失败，父控需在允许子进程管道的标准环境复跑。旧失败日志保留。
- 本轮整改（先复现再改；详见 `control.js` / `index.js`）：
  1. **outbox 落盘串行化**：旧实现固定 `${file}.tmp`，并发 append/ack/flush 互相 rename，30 个并发 append
     仅 4 个 fulfilled（ENOENT），标准 Node 入口还出现 EPERM rename。现所有状态变更与落盘在单一 mutation 队列
     中完成，落盘复用 `util.atomicWrite`（随机临时名 + Windows EPERM/EBUSY 重试）；写失败回滚内存状态。
     `takeBatch`（以及保留给直接调用方的 `markSent`）在 HTTP 前持久化“可能已送达”，压缩只合并 `lastSent`
     之后的未发送事件；`nextSeq` 随压缩窗口精确续接，不再产生空洞。并发 flush 由 `flushQueue` 串行化，
     append/ack 仍可在网络等待期间前进。
  2. **新激活序号命名空间**：outbox 文件持久化 `plugin_instance_id`。新实例加载时保留全部未确认事件的
     `event_id`/payload，从 1 重编号并标记未发送，`acked_seq` 归零；不再继承旧实例 ack 下限。同一实例内
     已发送/结果不明的事件保持原 seq/event_id 重试；`gap_from` 只丢弃服务端已确认的下界，不重排可能已送达
     的事件。覆盖旧 ack>0 且有未确认回执的新实例重载、服务端已接受但响应丢失、正常重启回读。
  3. **快照新鲜度**：`SnapshotCadence` 按协商 `stale_after_seconds` 的一半续发 `sessions.snapshot`（默认 10 秒
     TTL → 5 秒），空闲且 revision 不变也不会过期；`catalog.snapshot` 用完整 payload 签名（含
     `generated_at`/`expires_at`）比较，同 `catalog_revision` 只更新过期时间也会发布，并按 30 秒有界续新。
     注册/重连后 `reset()` 强制重发两类快照。覆盖空闲超过 TTL、同 revision 新 expires_at、服务重启重发。
  4. **服务换端口/轮换令牌恢复**：`#call` 传输失败时只重读一次发现文件；仅令牌轮换且端点不变时重试一次；
     `base_url`/`instance_id` 变化则失效连接并由心跳重置退避、重新注册，注册后强制重发快照并继续同一 outbox。
     同一实例短暂网络错误不重排任务、不伪造 ack。真实 Node 客户端 + 真实 Python 服务端测试覆盖停机后
     不同 loopback 端口、令牌轮换、注册/快照/outbox 继续。
  5. 测试竞态修正：真实 Node 客户端写 `ready.json`/`result.json` 改为临时文件 + rename，pytest 侧
     `wait_for_json` 等到完整 JSON；消除 `exists()` 与写入之间的空文件竞态。
  6. **flush 选择/标记竞态**：`flushEvents` 原先同步 `nextBatch()` 后再排队 `markSent()`；若延迟落盘的
     `persist()` 占住队列，期间排队的 append 可能压缩/重编号未发送窗口，flush 仍发送已从 outbox 删除的旧对象，
     ack 其旧最大序号后会误删从未发送的关键回执。现 `takeBatch()` 在一次 mutation 中完成“选择连续批次 +
     标记 sent + 落盘 + 返回不可变 wire 快照”，flush 不再持有可被并发压缩改写的对象。新增 Node 回归用延迟
     `fs.rename` 调度复现该交错；父端原 probe 复验为 `transmitted=2`、`critical_receipt_transmitted=true`、
     `acked_seq=2`、`pending=0`、`ok=true`（见 `a2-probe-flush-race.json`；父端 probe 脚本未改）。
- 父端原 probe 复验（项目路径放在 `%TEMP%`，因为本会话子进程不能写 `.run-data`；probe 脚本本身未改）：
  `node .run-data/probe-outbox.mjs <tmp>` → 30/30 并发 append fulfilled、disk 30 项；新激活
  `restored_ack=0`、`first_pending_seq=1`、保留 `retained-receipt`，`ok=true`（`a2-probe-outbox.json`）。
- 真实服务只读核对（不伪造 heartbeat/state）：本机控制面 pid 24096、`http://127.0.0.1:45424`、
  `api_version=bridge-control/1` 仍在线；`/health`、`/sessions`、`/models`、`/mcp` 正常返回，
  `connections=[]`、`sessions.reason=no_sessions_snapshot`、`configured_parent_session_id=session-bcbb1460-39d1-4240-ac39-fc898678a3e9`。
  当前安装插件 revision 仍为 `sha256:db8bd848…`（早于本轮改动），presence 仍报
  `control_plane.discovery=discovery_missing`，`outbox_pending=3`；因此**实机注册、2 秒心跳与快照续新尚待父控
  排空活动执行后重载插件验证**。本轮未重载/卸载承载任务的插件，未重启服务，未改配置、凭据或 ACL。
  证据：`.run-data/tests/0.2.1/dsh-plugin-live/a2-live-readonly.json`。
- 运行环境限制（沿用首轮已定位结论，不重复耗时诊断）：本会话子进程对 `.run-data/` 无写权限，pytest basetemp
  与 Node 临时目录放在 harness 允许的 `%TEMP%` 子目录，日志由工作区文件工具落盘；Python 3.14 的 0o700
  basetemp 问题继续只通过既有 `%TEMP%\dsh-bmWqP6\dsh-shim`（非产品代码、不改断言）规避；管道 stdio 子进程
  仍被沙箱拒绝。未因这些边界改 ACL、沙箱策略、凭据或产品权限。
- 未运行：会话迁移相关测试（本轮明确排除）、真实模型调用、真实 GUI 验收、真实插件重载/卸载、控制面服务重启。

## 2026-10-28 补丁版本 0.2.1

主程序/Python 核心、桌面 CMake/Rust 包与锁文件同步为 0.2.1；MCP/能力描述使用 Python 包版本，Qt 界面和应用版本使用 CMake 版本。DSH 插件保持独立版本 0.3.0；历史安装目录、协议/schema 版本与旧验收记录不变。Release 构建通过；现有 `tests/test_mcp_stdio.py::test_stdio_initialize_plan_and_unknown_field` 使用 `.run-data/tests/0.2.1/version`，1 passed。仅版本调整未新增测试、未重复全量业务验收或清理历史产物。

## 2026-10-28 会话弹层与折叠布局修复

沿用 Qt --smoke-output / --smoke-transfer 和 	ests/conftest.py::make_workbench_fixture 的 7 任务夹具，无新 suite、runner 或依赖。使用 scripts/build-desktop.ps1 构建后，串行运行 1500×940、1024×760，输出 .run-data/ui/0.2.0/layout-repair/{wide,narrow}；同一夹具只允许一个桌面服务，不能并发启动。

- 修复前已复现长标题/250 项会话撑满弹层、原生折叠状态不进入折叠记录；用户截图进一步复现层级折叠隐藏详情后造成整页纵向散开。
- 现有 smoke 补充弹层宽高/锚点/滚动/Esc/键盘选择，刷新夹在两次点击之间、原生展开状态同步、折叠后保留选中任务详情及顶端布局；不再把详情隐藏视作正确行为。整栏标题按钮收起、工具栏恢复和宽度保持继续覆盖。
- 顶栏与窗口按钮为 35px，顶部通栏拖拽带 15px，分别比原值增加 3px；原生命中、按钮排除、边缘缩放、最大化/还原/关闭沿用现有 chrome 检查。此次只修改 Qt UI；未重跑 Python 全量套件或模型执行。
- 最终宽/窄 smoke 的 hierarchy、migration、chrome、workbench、connections、close 检查通过，已实际打开并检查折叠截图。修复版已部署；真实项目原生双击收起后跨刷新仍为 Collapsed，详情/时间线保留；真实会话列表弹层截图位于同目录 real-session-picker.png。现场界面操作未发送模型请求，人工验收仍由用户确认。

## 2026-10-27 原生会话发现、选择桥接与 Codex → DSH 导入

开发前工作区已提交为 `dd53c9e`。维护现有 `test_session_transfer`、`test_panel`、`desktop-plugin.test.mjs` 和原 Qt smoke；原生目录夹具归并到 conftest，没有新增独立 suite/runner，没有把真实聊天复制为 fixture。原离线转换、权限、项目隔离、旧轮次隔离和业务状态机覆盖保留。

- 完整入口：设置 `TEMP/TMP=.run-data/tests/0.2.0/node-temp`，并以 `CONDUCTOR_DSH_NATIVE_MODULES=.run-data/research/dsh-native/node_modules` 启用现有 Node suite 的可选原生模块检查；运行 `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/native-accepted-final`。最终 **220 passed、2 skipped**（143.13 秒）；两个跳过项仍为既有可选门禁，Node 原生模块检查实际启用。HTTP 测试需允许本机环回套接字；受限沙盒的 WinError 10013 不视为产品失败或通过。
- Node 原生格式检查使用安装版 DSH 0.2.1-rc.2 的真实 Session、JSONL persistence 和 Windows 原生锁实现；只读提取必要依赖到忽略的研究目录（42 个包，约 10 MiB），未安装外部依赖、改写应用二进制或调用模型。验证 V4 surface/turn/step、provenance、落盘、独立回读和重新构造 Session；模拟宿主还覆盖 stat 返回 undefined、Cordis 可选服务须通过 get() 获取、重复导入不重建。
- Release Qt/Rust 构建与部署通过。沿用 `--smoke-transfer`，在同一隔离项目检查 1500×940 和 960×760：14 项迁移检查全部为 true，包括原生来源选择器、预览后导入按钮启用、按钮在窗口内、全宽预览及原导出；连接检查通过并实际打开桥接选择器，Codex/DSH 各 1 个合成原生候选。已查看宽、窄 migration.png、connections.png 和 native-bridge-picker.png。图片/JSON 位于 `.run-data/ui/0.2.0/native-sessions/{wide,narrow}/`。GUI smoke 不点击真实导入或桥接；真实链路单独验证如下。
- 真实项目 1500×940 的同一 GUI smoke 也通过，实际可见 8 个任务、无待审批，桥接选择器列出 54 个 Codex / 5 个可绑定 DSH 根会话；原生目录里的子会话不混入根会话选择。证据位于该目录 `real/`，已查看实际选择器截图。重新打开时，Codex 与 DSH 两端都会回读已保存选择；HTTP 合同覆盖此行为。
- 本机只读发现初次为 52 个 Codex / 5 个 DSH，会话列表不依赖主控登记；当前聊天原生状态 working。修复了 1 MiB 尾部漏掉长轮次开始的实际问题，现为首次有界 8 MiB、后续增量追踪；初次约 1 秒，缓存约 0.27 秒。原生导入验收后目录含 2 个新增合成 DSH 会话，后续统计还会随用户会话变化。
- 真实 DSH 验收：Conductor 插件已经重载并声明 `native_sessions.v1`。合成历史 `native-acceptance.jsonl` 的 4 条消息导入到 `session-conductor-5bfca4b5eb46bf84b06221a7876f62bb`；插件重载后经真实 resume、flush、独立 persistence reader 回读通过。另一段 2 条合成历史新建到 `session-conductor-acedcdb1c9f8de7b2afb54801443daf8`，重复导入返回同一目标。两者均为 V4、在原生目录可发现且在 DSH 实时会话列表可选，回执 native_verified/native_readback=true、automatic_execution=false。证据：`live-import-native-readback.json`、`live-import-fresh.json`。
- 真实桥接验收经桌面 human HTTP：选择当前 Codex 和原配置 DSH 父会话 `session-41799b4b-3aee-478e-b493-3213f80894de`，完成原生恢复回读、保存选定主控及未来路由、发出项目 MCP 调用边界重载信号。验收后恢复原选择标记；config.toml 字节保持不变，无任务 owner/原执行路由迁移。证据：`live-bridge.json`。未发起模型请求、原生工具或审批。
- 保留的失败及修复依据：开发前完整门禁 206 passed、2 skipped、6 failed（1 项旧模拟宿主缺新增依赖，5 项受限环回权限）；中间原生目录缓存曾反向抬升已经失去项目绑定的 Codex 状态，4 项旧隔离测试复现后修正为新鲜的注册会话探测优先。实机首次导入误把 stat 空值当作存在，随后暴露直接读取未注入 sessions 属性；分别补入现有 Node 合同，修复为显式检查返回值和 ctx.get('sessions')。早期 `live-import*.json` 失败/unknown 记录保留，不能用此前模拟或格式绿灯替代实机结果。
- 运行维护：只临时切换 Conductor 行以重载插件，每次原样恢复最新 profile；发现一处无关 name 更新时停止使用旧备份，另存新快照保留用户改动。期间核验到 DSH 主进程已退出，未发现当日新增崩溃报告；重新启动原安装版继续验证，不推断退出原因。profile 私有备份和临时诊断脚本仅在忽略的 `.run-data/packages/native-session-runtime/`，不可提交或对外分发。

工具历史作为文字参考，隐藏推理、附件、凭据/授权不跨 Harness 迁移。导入和原生恢复已验证；用户亲自续聊的主观接受度、真实模型质量、全部 compaction/附件的无损恢复未计为通过。新能力及接口见 [SESSION_MIGRATION.md](SESSION_MIGRATION.md)。

## 2026-10-26 Codex 连接与原生运行状态补全

复用 `test_panel` / `test_mcp_stdio` 与原 GUI smoke。先观察 6 项功能缺失失败，再实现 MCP worker 的独立实例心跳、关闭离线与 Codex 原生事件读取；另先复现旧轮次完成事件把新轮次误判为空闲，再按 turn_id 修正。无新增 suite 或 runner，转换器、DSH 插件和业务状态机未改。

- 最终命令：`.venv/Scripts/python.exe -m pytest tests/test_panel.py tests/test_mcp_stdio.py -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/codex-runtime-verified`，**47 passed、1 skipped**。跳过既有未指定 wheel 的包验收；本轮未重跑全量。覆盖真实 stdio 子进程心跳推进、关闭离线、同身份多实例独立、原生执行/完成/中止、过期不推测、旧轮事件隔离、项目绑定、源只读、正文不外泄及既有 HTTP/stdio/重启合同。
- 真实当前聊天按环境提供的 `CODEX_THREAD_ID=01a167d0-0584-79b3-8c64-957dc21e7480` 绑定本项目；先确认当前 MCP 未绑定，重启它自己的 worker 后连接，没有切换其他项目。重新启动 worker 后绑定保留。只读核对真实 Codex `state_5.sqlite` 和匹配 rollout 的事件类型，处理 Windows verbatim cwd 前缀后匹配成功；独立复验为 MCP connected、native working、probe confirmed/method=codex_native_events。没有模型请求或任务派发。
- Release 构建及实际 1500×940 宽窗检查、960×760 窄窗检查使用 `.run-data/ui/0.2.0/codex-state/`。宽窗使用真实 Codex 主控的 MCP 心跳与原生轮次；窄窗复用测试的真实 stdio 子进程但无 Codex 原生日志，确认 MCP 在线不伪装模型执行中。按钮随所选 Harness 切换，Codex 下实际点击主动验证；会话点击、双击详情、优先显示正在执行会话及图标/边界检查通过。
- 只读原生检测按本机已检查的格式提供证据；没有新 API key、没有新建/恢复 Codex thread、没有写原生会话索引或复制正文。MCP telemetry 只记身份、PID、心跳和已知操作名，不记参数/工具结果。正常 worker 关闭只关闭自己的实例；旧实例退出不覆盖其他在线实例。配置读取失败或原生状态未知时不推测运行中。用户人工验收仍待完成。

## 2026-10-26 可视化连接验证与会话详情

复用 `test_panel` 与 `test_adapters`、既有原生 `--smoke-output`，没有新增独立 suite/runner。先观察缺失 `conductor.connections` 和 `/api/connections` 的 8 项失败，再实现；会话详情先观察缺失 source 字段的失败，再纳入心跳与历史的合并投影。

- 定向最终命令：`.venv/Scripts/python.exe -m pytest tests/test_panel.py tests/test_adapters.py -k 'not desktop_plugin_lifecycle' -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/connections-final`，**51 passed、1 skipped、1 deselected**。覆盖新鲜/过期/未来时钟/损坏/停止心跳、路由与插件分离、主控登记不等于在线、真实新心跳与缓存超时、会话目录/执行状态/历史来源、字段白名单、HTTP 权限/Origin 及主动等待不阻塞被动查询。跳过原有 Herdr 实机检查；排除的 DSH 插件生命周期属于本轮未修改的插件范围，不据此声明它通过，也未重跑全量。
- 原生 Release 构建成功。`.run-data/ui/0.2.0/connections/wide` 为真实项目 1500×940；`narrow` 为隔离合成项目 960×760。新 connections.json 检查被动快照、图标、Harness 条目点击、会话详情匹配、双击详情、主动验证按钮及边界。早一轮实际 DSH 观察到了新心跳，但绑定父会话未上报，故只确认插件在线，不宣布路由就绪；最终实测时本项目 presence 已上报 stopping=true/updated_at=0，主动结果为 unavailable，界面如实显示停止而非延用早前绿灯。窄窗的新心跳仅由隔离测试夹具提供，不是第二次真实 DSH 验收。
- `empty-restart` 在隔离空项目 1024×760 验证无心跳时不亮绿灯，以及原重启功能更换后端并保留记录与选择。该结果属于最终仅增加详情/图标 smoke 检查之前的同轮构建，适用范围分别保留。
- 首次 GUI smoke 出现 0xc0000005，Windows 错误偏移落在 Qt 的 `QTreeWidgetItem::isExpanded`。定位为原树层级 smoke 跨 `processEvents` 保留裸指针，期间被自动刷新替换；已隔离同步夹具检查期间的刷新，并在事件之后按稳定 ID 重新取节点。失败摘要保留在 `connections/first-run-failure.json`，修复后重新通过原树层级检查及连接页面检查；没有忽略异常后记作通过。
- 界面截图已打开检查；图标直接来自保留许可证的原始品牌 SVG，运行时离线。界面和后端均不发送模型请求、不派发任务、不审批或迁移原生会话。用户人工验收尚待完成；本轮未修改/安装/热加载 DSH 插件，工作区其他插件改动保持原样。能力和接口见 [WORKBENCH.md](WORKBENCH.md)。

## 2026-10-26 UI / 会话迁移迭代前快照

本轮先保存当前工作区，包括 DSH 0.3.0 集成插件的进行中改动。提交前沿用完整 pytest 入口，`--basetemp .run-data/tests/0.2.0/pre-design-checkpoint`，实际结果 **176 passed、2 skipped、1 failed**。失败项为 `test_desktop_plugin_lifecycle_in_mock_native_host`：现有 Node 模拟宿主的模块解析未提供新增 `@deepseek-ai/dsh-scope` 依赖，导入 `plugins/conductor-dsh/src/mcp.js` 时出现 ERR_MODULE_NOT_FOUND。该快照不作为插件升级、真实 DSH 联调或全量通过版本；未为提交而安装依赖、修改运行插件或调用模型。

本地快照已提交为 `365b40a`。之后的会话迁移基础沿用原 pytest 入口，新 `test_session_transfer` 长期负责跨 Harness 离线转换，不承担真实原生恢复验收。定向输出 `.run-data/tests/0.2.0/session-transfer`，**14 passed**；已先观察功能缺失、内容顺序与无效元数据的失败，再实现/修正。完整入口 `--basetemp .run-data/tests/0.2.0/session-transfer-full` 复验 **190 passed、2 skipped、1 failed**，失败仍为上面同一插件模拟宿主的 ERR_MODULE_NOT_FOUND；转换器没有改该插件或 mock。

CLI 使用复用测试构造器生成的合成 Codex JSONL，向 `.run-data/research/sessions/handoff-demo` 导出 bundle/report/handoff，实际结果为 context_handoff、native_resume_verified=false、automatic_execution=false。没有复制真实对话作为 fixture，没有向原生会话库写入或发起模型调用。格式调查与门禁见 [SESSION_MIGRATION.md](SESSION_MIGRATION.md)。

迭代前 UI 审视使用新构建的原生窗口，1500×940、DPR 1.5，截图与 workbench/chrome/hierarchy 等结果在 `.run-data/ui/0.2.0/design-audit`，已检查展开/折叠/审批空状态三张实际图。该阶段尚未修改布局；随后已按用户组合选择实现，最新结果见下一节。审视记录见 [UI_UX_REVIEW.md](UI_UX_REVIEW.md)。

## 2026-10-26 已选组合布局与桌面离线迁移

后续独立分页调整：只修改 `migrationview.{h,cpp}` 布局和原有 smoke 检查，不改转换器/HTTP 合同。重新 Release 构建并在同一隔离夹具验证 1500×940 与 960×760，输出 `hybrid/migration-page-wide`、`hybrid/migration-page-narrow`，各 **11 项迁移检查通过**；已实际查看两张 migration.png。覆盖顶部表单、整页宽度预览、底部操作、兼容性标签及真实离线导出。未重复运行 Python 全量测试，以下全量结果仍属于此前后端版本。

- 基线为本地提交 `365b40a` 加本轮未提交改动。复用原 `test_panel`、`test_session_transfer`、GUI smoke 入口；合成 JSONL 构造器归并到 `tests/conftest.py`，没有复制真实对话、另建独立 runner 或退役既有覆盖。
- 定向命令：`.venv/Scripts/python.exe -m pytest tests/test_panel.py tests/test_session_transfer.py -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/hybrid-contract`，**27 passed**。新增桌面接口先确认缺失路由的失败，再实现；覆盖 human/read/plugin/Origin 边界、预览指纹绑定、源变化拒绝、固定输出目录、幂等导出与源不变。转换器合同继续覆盖三种来源的明确支持范围。
- 全量命令沿用统一入口，`--basetemp .run-data/tests/0.2.0/hybrid-full`，**191 passed、2 skipped、1 failed**。失败仍为迭代前同一 DSH 模拟宿主缺少 `@deepseek-ai/dsh-scope`；本轮未修改该插件或 mock，不声明全量通过。未设置真实 Herdr 或 wheel 验收环境变量。
- `scripts/build-desktop.ps1 -Deploy` 原生 Release 构建成功。沿用 `--smoke-output`，新增 `--smoke-transfer` 只对明确的合成来源执行真实检查和离线导出；不调用模型，不写入原生会话库，不触发真实审批。
- `.run-data/ui/0.2.0/hybrid/` 保留宽窗真实账本（1500×940）、隔离多状态夹具（1500×940）、窄窗夹具（960×760）、空项目（1024×760）的截图和机器结果。树筛选/双击折叠/层级保持、任务切换与依赖跳转、单行省略、导航/窗口控件、图标尺寸检查均通过；夹具宽窗和窄窗的迁移七项检查通过，包括预览后才允许导出、实际生成文件、固定主动作可见及不宣称原生恢复。
- 最后一次窄窗工具栏调整后重新验证宽窗与窄窗；空项目及宽窗多状态结果属于该调整前的同轮构建，不冒充最新可执行文件的重复验证。最终文件与构建对应关系记录在 `hybrid/runtime-verification.json`。合成迁移包仅写入隔离夹具项目。
- 已打开源设计与运行截图，并以同一输入的全图及局部对照完成视觉修正；结果见 [design-qa.md](../design-qa.md)。真实可见窗口截图与服务状态、Python 测试各自保留证据，尚未进行用户人工验收、屏幕阅读器或跨显示器 DPI 验收。

统一入口为项目 `.venv\Scripts\python.exe -m pytest`，复用现有 fixture 和 suites；没有新增任务专用 runner。测试不自动下载依赖、不调用模型、不安装 DSH 插件。

```powershell
New-Item -ItemType Directory -Force .run-data/tests/0.2.0 | Out-Null
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/current
```

仅在上次测试退出、目录确实为本套件生成物、路径与重解析点均核对后复用 basetemp。pytest 在 Windows 创建的 `*current` 联接属于临时输出，清理时不能沿联接扩展范围；不要清理 `.conductor/` 业务账本。受沙盒禁止的回环连接需要在允许 loopback 的进程中单独执行 panel suite，不得伪报通过。

| 能力 | 维护入口 | 实际边界 |
|---|---|---|
| DAG / 状态 / 需求 | test_dag、test_fsm_integration_mock | 模拟执行器，不代表模型质量 |
| 作废任务的依赖替换/撤销 | test_dag、test_multi_brain、test_fsm_integration_mock、test_mcp_stdio、test_panel | 取消不自动满足依赖；显式硬边集合更新、并发冲突/派发竞争、无环、原生排空/审批、所有权、审计持久化和工作台投影；不改游戏业务图 |
| 派发幂等、未知结果、占位竞争 | test_idempotency | 多线程与持久账本，不外发 |
| 主控所有权、计划修订、交接 | test_multi_brain | 同用户应用层权限 |
| 交付契约、Herdr argv/JSON、DSH mailbox | test_adapters、test_schemas | subprocess 假 CLI/临时队列；不等于 DSH 实机 |
| MCP 握手、工具发现、对象数组、全局安装与项目绑定 | test_mcp_stdio | 真实 stdio 子进程；双项目隔离、未绑定拒绝、禁止换绑、配置保留与安装幂等；不调用模型 |
| Conductor 自重启、运行时目录与恢复 | test_mcp_stdio、test_panel、desktop-plugin.test.mjs；现有 GUI smoke --smoke-restart / --smoke-reload | 真工作进程更换与新代码加载、原绑定/只读/审批/尝试保留、项目隔离、崩溃遗留发现文件恢复、活实例拒绝、A/B/A幂等和双宿主解析/写入失败恢复。一键重启只改临时夹具里的 Conductor 代次并保留其他服务器的密钥；不改用户主目录或调用模型 |
| worktree、依赖集成与 Windows ACL 准备 | test_workspaces | 真实临时 Git 仓库与目录 ACL；不改用户项目 ACL |
| 本地面板 HTTP | test_panel | 真 loopback HTTP、临时账本；不等于可见 UI |
| 桥接控制面 `/api/bridge/v1`（注册、快照、心跳事件、命令/操作、幂等、outbox） | test_bridge_control、desktop-plugin.test.mjs | 真实 Python 服务端与真实 JS 客户端双进程环回合同；ack 先落盘、outbox 串行落盘与并发 append/ack/flush、按 plugin_instance 重置序号、结果不明同 seq/event_id 重试、空闲快照 TTL 续新、同 catalog revision 新 expires_at、服务换端口/令牌重发现、令牌角色边界、体积上限、失败重放保持原状态码；夹具不代表已安装插件实机注册，不派发模型 |
| 连接验证与会话详情 | test_panel、test_adapters、test_mcp_stdio；原 GUI --smoke-output 的 connections.json | DSH/MCP 心跳、独立实例、Codex 原生轮次与工作区隔离、过期/旧轮不推测、主动验证、点击 Harness/会话；不代表模型账号可用或原生续聊 |
| 会话离线转换与桌面导出 | test_session_transfer、test_panel；原 GUI --smoke-transfer | 合成 Codex/Claude/DSH 明文合同、分支与顺序、源只读/不覆盖、权限和预览指纹；实际离线包不代表目标原生恢复 |
| 审批持久化、父聊天路由、争用与失效 | test_approvals、test_panel | 原生审批用夹具；覆盖真实 SQLite 多连接与 HTTP 三种令牌 |
| DSH 审批客户端与多项目插件 | 现有 desktop-plugin.test.mjs，由 test_adapters 调用 | 关联指纹、取消、回执、离线安装/升级、多项目动态发现、父会话隔离与全局并发上限；不调用模型或原生提权 |
| 上游拒绝分类与历史失败重评估 | test_adapters、desktop-plugin.test.mjs、test_fsm_integration_mock、test_mcp_stdio；共享 failure-cases.json | Python/JS 分类一致、旧 executor 保留、有审计恢复、证据/配置失效、原主控与预算守卫；夹具不代表供应商恢复 |
| Rust / Qt 原生框架 | scripts/build-desktop.ps1；桌面 --smoke-output | 实际原生 Release、真实账本窗口与隔离审批夹具；不自动点击允许 |
| Agent 树、任务阶段、依赖与交付 | test_panel、test_state_hub_and_diagnostics；现有 GUI --smoke-output；conftest.make_workbench_fixture | 覆盖最近派发、工具进度触发状态版本更新、DSH 回传入账、重试后查阅旧交付、直达任务详情及窄窗操作按钮文字边界 |
| 按执行尝试查看 Agent 消息 | test_panel、test_codex_executor_and_models；现有 GUI --smoke-output | 用原生格式夹具覆盖 Codex 回执关联、DSH 中间与最终回复刷新、Codex 和 Cursor CLI 结构化消息、重试后回看及跨任务拒绝 |
| Cursor 主控与取消后恢复 | test_mcp_stdio、test_fsm_integration_mock、test_schemas | host=cursor 与 Codex 默认绑定隔离；cursor:default 在父聊天验收；cancelled/drained 的 resume 不消耗两类预算、不自动派发并冻结 DSH 路由。不改游戏账本，不调用模型 |
| 父子 Agent skills 与通信模板 | test_schemas；scripts/sync-agent-skills.py --check；skill-creator quick_validate.py | 模板匹配实际 MCP/schema、便携副本无漂移、隔离账本交付/验收解锁；不调用真实模型 |

`CONDUCTOR_HERDR_LIVE=1` 只启用真实 Herdr 连接/JSON 列表检查，不派发模型任务。真实 Harness 验收与测试夹具分开记录。

源码版本为 0.2.0；当前实现基于 HEAD 365b40a 加工作区未提交改动。测试输出位于 `.run-data/tests/0.2.0/`，打包输出位于 `.run-data/packages/`，运行期状态位于项目 `.conductor/`，三者用途不同。定位现场和安装恢复备份暂时保留，不清理业务账本和任务 worktree。

## 2026-10-23 实际结果

- 最终现有套件：`CONDUCTOR_HERDR_LIVE=1`，`--basetemp .run-data/tests/0.2.0/dsh-final`，**49 passed**。含真实 Herdr 0.9.5 列表接口；其他 Agent 故障场景仍使用夹具。Windows 上不启用该标志时为 48 passed、1 skipped。离线安装器补验仍复用现有 Node 插件 suite，由原 pytest 入口运行，dry-run/备份/其他配置保留/拒绝覆盖均通过。
- Edge 独立 profile 真实渲染：`CONDUCTOR_PANEL_URL=面板完整地址 node tests/panel-browser.mjs`，1440/768/390 三个宽度均无页面异常、无页面横向溢出，能加载真实的 accepted/cancelled 任务及详情。截图、机器结果在 `.run-data/ui/0.2.0/`；这不是人工可用性验收。
- 最终安装包：`.run-data/packages/agent_bridge-0.2.0-py3-none-any.whl` 与 `conductor-dsh-0.2.0.tgz`。从 wheel 本身隔离导入，验证 UTF-8 schema/HTML 资源、新 stdio MCP 的 18 项工具与对象数组契约，并真实调用 wait 读取已 accepted 的下游任务；插件包源码与运行插件源码一致。尺寸与 SHA-256 见同目录 `package-verification.json`，均通过。
- 真实 DSH：用户选定的原生父会话 `session-41799b4b-3aee-478e-b493-3213f80894de`，provider `agent2`，model `ds-4.1-f`。插件已离线安装到当前 Desktop profile 并热加载，父会话保持可用。
- `live-dsh-file-20261023`：原生子会话 `session-173f8aa4-7109-4f43-95c7-e732b9aa63fb` 只使用 write 工具，写出真实文件和本次 JSON 交付。主控独立核对 UTF-8 字节、原生日志中的模型/工具/turn 完成、原目录隔离，再提交验收，状态 **accepted**。结果提交 `e0e2ea255b182aea7dff3ebe908d34860706a4ba` 只存在于自有任务分支。主控记录了交付摘要字节数 25 与实测 24 的 minor 偏差。
- 证据：`.run-data/native-live-result.json`；完整主控复验日志在该文件引用的工作区 `.conductor/artifacts/<attempt>/main-review.log`。原目录没有新增 `bridge-acceptance.txt`，没有合并或推送用户分支。
- 首次 shell 尝试 `live-dsh-20261023` 因 DSH Windows 沙箱 `SetNamedSecurityInfoW / Win32 5` 进入权限审批，用户在父聊天看不到该子会话请求。已通过原生取消等待 handle 排空后记录 **cancelled**，没有批准 danger-full-access，未计为通过。审批状态订阅从错误的同名 Cordis 事件改为实际 `session/event`，多请求等待/清空/恢复的回归已纳入现有套件；修正版本已热加载。
- 真实验收还发现 Git 2.56 在已有忽略目录下对排除 pathspec 报错；已改用 Git 文件列表、literal pathspec 与 NUL 输入保存自有任务提交。现有 worktree suite 已加入真实 `.gitignore` 与交付目录，修正后通过，原任务继续验收成功。

- Windows ACL 根因已通过实际 DSH 源码和重测确认：目录所有者的隐式权限不包含原生沙箱修改完整性标签需要的 WRITE_OWNER。桥接只在新建自有 worktree 保存原描述，并给现有所有者补齐可继承的该权限；非所有者、项目外重定向路径拒绝操作。只给根目录补权仍会让原有子目录拒绝写入，因此最终准备覆盖继承，不授予 FullControl，也不改主项目权限。
- `live-dsh-shell-20261023`：首个尝试 shell 启动成功但交付子目录拒绝写入，保留失败现场；确认执行已结束后，通过一次显式整改开启 a2。a2 在默认 workspace-write 沙箱中调用真实 pwsh，计算 6*7、写出 33 字节文件及实际日志，完整交付通过主控验收，状态 **accepted**。原生子会话 `session-d685982f-ca17-4169-8e8c-21ddd3ed811f`，无审批请求、无 sandbox escalation。主控记录了调试输出与原子替换声明的 minor 偏差；证据在 `.run-data/native-shell-live-result.json` 引用的日志中。
- 真并行 DAG：`live-dsh-parallel-a`、`live-dsh-parallel-b` 的不同原生会话同时处于 working，观察证据 `.run-data/dsh-parallel-observation.json`。主控分别核对文件字节和原生模型日志后 accepted；下游 `live-dsh-aggregate` 在上游验收前派发被拒绝，两项 accepted 后才解锁，其独立 worktree 自动合入两个结果提交，原生 DSH 读取上游并生成聚合文件，再由主控验收为 **accepted**。Windows Git 检出把上游 LF 转为 CRLF，因此同时核对上游提交 blob、工作区文本与最终产物严格 LF 字节；未改变全局 Git 策略。
- 全部真实任务均使用用户指定的原生父会话和 `agent2 / ds-4.1-f`，当前共 5 个 accepted、1 个 cancelled，没有遗留 running/blocked/cancelling 任务。完整工作流和审计在 `.run-data/dsh-workflow-result.json`、`.run-data/dsh-workflow-audit.md`。主分支 HEAD 仍为 377497b，原有未提交工作保留。

当前范围按用户最后指示收敛到 DSH，Pi 及双引擎联调暂缓。仍需人工验收的边界：DSH 独立 worktree 子会话的权限提升审批不保证出现在原父聊天；面板展示请求上下文及子会话 ID，但不代替原生审批。无法定位时应取消原尝试，不能关闭沙箱或换 ID 自动重派。默认沙箱的 shell 已正常执行，不依赖批准提升权限。

早前连接缓存曾为 0.1.0，后来重新连接已验证 0.2.0。新增审批工具后仍需再次重载连接；不能把旧连接的工具列表当成当前源码的能力。

## 原生桌面与审批框架增量验收

- Rust 1.89 / MSVC 19.51 / Qt 6.8.3 原生 Release 已构建，Rust 无第三方 crate。精简 `.run-data/desktop/app/` 为 **23,440,040 字节（约 22.4 MiB）**，不含已有 Python 环境。构建中间文件保留在 `.run-data/desktop/build/`，没有清理先前诊断输出。
- `--basetemp .run-data/tests/0.2.0/desktop-full`：**54 passed，1 skipped**；此轮未启用 Herdr 实机标志，不外发模型。新增 context 查询和客户端修正后，受影响 suites 复验 `.run-data/tests/0.2.0/desktop-contract-final`：**19 passed，1 skipped**。最终 stdio 工具发现/收件箱守卫及审批/HTTP 复验 `.run-data/tests/0.2.0/desktop-mcp-final`：**10 passed**。复用原 HTTP/插件/MCP suites；新增 test_approvals 独立负责长期审批领域契约，没有退役现有合法测试。
- GUI 实际加载主项目账本并截取窗口：`.run-data/ui/0.2.0/desktop/{tasks,approvals}.png` 与 result.json，7 个任务、6 个 accepted，无实际 pending 审批。隔离夹具项目在 `.run-data/ui/0.2.0/desktop-fixture/proj/`，其 capture 显示 1 个模拟请求、允许/拒绝按钮可用；该夹具不执行工具，不是 DSH 提权成功证据。正常关闭后发现文件被清理。
- MCP 现新增 `conductor_approval_inbox`、`conductor_approval_decide`，wait 返回主控所属待审批；持久化记录父聊天绑定、完整动作指纹、明确回复和原生回执。插件/人工/只读令牌分别验证。主控不会从普通任务指令推断提权许可。
- 待联调：用户新增 DSH 原生 approval/request 插件；真实请求到父聊天与 GUI、用户明确决定、原生服务放行/拒绝、匹配原生审计回执的全链路。当前 GUI 不包含聊天模型 loop 或计划编辑器；派发/验收继续在主控聊天操作。拉取接口不保证空闲聊天主动唤醒，其他 Harness 只预留路由契约。
- 最终 HTTP 错误响应及有限值 JSON 输入收口后，`.run-data/tests/0.2.0/desktop-http-final`：**7 passed**。该项是影响范围复验，不替代上面的全量与原生窗口证据。
- 既有 `.run-data/packages/` 下 Python wheel/插件 tgz 属于此前 18 工具版本，本次没有冒用它们证明新增审批功能。原生入口和新接口应使用当前源码运行；后续正式发布时统一重打包。

## Herdr 风格任务工作台

- 只修改桌面展示和 `/api/state` 的展示投影；复用现有 test_panel 和 GUI smoke 入口，新增公共夹具覆盖长标题、执行/阻塞/待验收/待依赖/取消、缺失原生会话标识。没有新增独立 runner、外发模型或改变审批协议。
- Python 影响范围：`.venv/Scripts/python.exe -m pytest tests/test_panel.py tests/test_approvals.py -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/workbench-final`，**10 passed**。
- Rust/Qt Release 已构建。真实项目 `.run-data/ui/0.2.0/workbench/`；多状态夹具 `.run-data/ui/0.2.0/workbench-fixture/{capture,narrow}/`；空状态 `.run-data/ui/0.2.0/workbench-empty/capture/`。GUI 输出图片和 workbench.json，区分真实账本与演示夹具；演示不执行命令。
- 最终精简运行目录 **23,591,592 字节（约 22.5 MiB）**，不含 Python。真实账本显示 7 个任务、6 个已验收，以及 9 个调度/会话/执行关系节点；选中汇总任务可见 2 条前置依赖。程序哈希、窗口及交互结果记录在该目录下 runtime-verification.json，更新后的主工作台已打开。
- 已检查 Agent 筛选、无匹配搜索、依赖节点点击、刷新选择保留、卡片不重叠与内容边界。宽窗口 1500×940，窄窗口 960×760，空项目 1024×760；Qt 在实际 Windows DPI 下渲染。阶段进度不表示模型百分比，取消不计入验收分母；Agent 父子关系与任务依赖分别验证。
- 旧的 `.run-data/ui/0.2.0/desktop/` 是此前初版窗口证据；本轮图片以 workbench 目录为准。没有清理诊断记录、业务账本或用户任务。

## 灰阶主题、折叠与长名称增量验收

- Qt 原生主题采用 Ant Design 暗色/紧凑规范与官方 outlined SVG；Rust/Python 调度、审批和账本逻辑未修改。复用现有 GUI smoke，不新增测试套件或外发模型。
- Release 构建通过；同一套 GUI smoke 覆盖真实账本 1500×940、多状态夹具 1500×940 / 960×760、空项目 1024×760，四个窗口均正常加载并退出。每项结果仍在上节 workbench 目录，替换本入口自己的可再生产物。
- `agent_collapse_ok`、`navigation_collapse_ok`、`agent_tree_always_expanded`、`single_line_names_ok` 均通过。检查折叠/恢复宽度、刷新不展开、折叠导航仍可切页、任务选择保留；真实关系树有 8 条父子连线，使用 #595959 灰色，无节点展开箭头。
- 长名称夹具在宽/窄窗口均实际触发单行省略，完整值保留在 tooltip 和可访问名称；卡片边界、无重叠、筛选、空搜索及依赖节点鼠标切换均通过。实际查看灰阶展开、同时折叠与窄窗口截图，修正了 Qt delegate 换行转换造成的文字裁切。
- 新增 `navigation-collapsed.png` 和 `both-collapsed.png`；程序 SHA-256、部署字节数和四场景结果集中写入真实项目截图目录的 runtime-verification.json。主工作台会以普通启动方式重新打开；这些结果不等于用户主观视觉验收。
- 主项目首次重开遇到失效发现文件：确认记录 PID 已退出、端口离线后，将文件保存在 `.run-data/desktop/stale-approval-bridge.json`，没有接管活跃服务或修改业务账本。该文件包含本地连接凭据，不应对外分享。
- 图标修正复验：SVG 显式使用逻辑坐标绘制，导航和折叠按钮统一 16px 逻辑尺寸，缓存多个 DPI 的清晰图像。现有 GUI smoke 增加 `navigation_icons_ok` 与 icons.json，7 个官方图标在 1 / 1.25 / 1.5 / 2 DPR 下的 28 组尺寸与非裁切检查均通过；实际窗口 DPR 为 1.5，已查看展开和折叠截图。此轮只复验主项目 GUI，前述夹具截图仍属于上一轮。

## 自定义窗口顶区与贴角按钮

- 继续使用原 GUI smoke，不新增 runner 或模型调用。Windows 实际命中测试验证系统标题栏已去除、顶区拖动、按钮不进入拖动区域、左/上/右下缩放边缘；按钮固定在客户区 `(width - 132, 0)`，三个 44×32 逻辑像素控件无间隔。
- 首次窗口检查发现最大化工作区与还原尺寸失败，修正后复验真实账本 1500×940 和隔离多状态夹具 960×760；最大化/还原、最小化后恢复、原生双击最大化/还原、按钮贴角、原工作台交互检查均通过。实际窗口 DPI 为 1.5，最大化客户区为系统可用工作区 1707×1019 逻辑像素，没有覆盖任务栏。
- `chrome.json` 保存几何、命中和窗口状态结果；`chrome-restored.png` 为实际还原窗口；`close.json` 证明关闭按钮隐藏窗口。进程正常结束后专属发现文件清理；没有终止 DSH 任务、改变审批或业务账本。图片仍复用上节 workbench 与 workbench-fixture/narrow 目录。
- 拖动与边缘缩放验证的是 Windows 原生命中路由，未自动拖动系统鼠标；跨显示器不同 DPI、Windows Snap 悬停面板和人工视觉接受度未计为通过。
- 窗口按钮反馈复验：按用户要求全部移除焦点描边，三按钮统一灰色反馈。现有 smoke 从实际控件抓图，覆盖三个按钮的 Tab/鼠标/窗口激活焦点共 9 种情况，确认没有蓝色描边，并检查三者按下背景一致；`caption_focus_has_no_ring` 与 `caption_pressed_feedback_consistent` 均通过。主项目窗口生命周期和原工作台交互一并复验通过；未重复运行 Python suites 或无关夹具。

## 主控、子 Agent 与任务的两级折叠

- 使用原 test_panel 与 GUI smoke；不改变调度、审批或 API 投影，不新增独立 runner。旧的 `agent_tree_always_expanded` 固定展开门禁已替换为默认展开和灰色连线检查；折叠由每个主控/执行会话的稳定 ID 管理。
- `tests/test_panel.py` 复验 **6 passed**，包括两个真实 BrainContext 的任务归属隔离。输出 `.run-data/tests/0.2.0/hierarchy-http`；首次受限沙盒的 HTTP 两例报 WinError 10013，另四例通过，原输出保留在 hierarchy。复验未调用模型；未因沙盒失败改变服务权限。
- GUI 入口新增 hierarchy.json：双击收起父/子节点、左右键展开、父级恢复后子级仍保持收起、刷新与选中节点提升、汇总卡片展开、未派发任务、三档视图与多主控隔离。第二主控和新到达节点使用内存视图夹具，验证新节点遵循当前层级及同名主控的会话区分；不写入主项目账本，不作为真实双主控模型执行证据。
- 实际画面复用 `.run-data/ui/0.2.0/workbench`、`workbench-fixture/narrow` 与 `workbench-empty/capture`；新增 child-tasks-collapsed.png、controller-collapsed.png、agents-only.png、controllers-only.png，分别展示真实账本和隔离夹具。主控显示子 Agent 与任务数，右侧同步收为汇总；任务选择与全局验收计数保留。
- Release 编译与真实账本 1500×940、窄夹具 960×760、空项目 1024×760 的最终检查均通过；程序 SHA 和各场景结果写入既有 runtime-verification.json 的层级增量字段。未重复运行无关 Python 套件；未修改其他并行工作新增的 skills、协议或 schema 测试。

- 会话分组与双击修正：桌面显示为主控 → 按绑定 session ID 分组的子 Agent → 任务，不再把每次 attempt/原生子会话额外算作 Agent。同会话多次执行合并且任务去重，缺失会话标识直接挂主控。移除所有节点 ＋/－ 控件；真实鼠标事件序列检查单击只筛选、双击只切换一次。上述三场景的 hierarchy/workbench/chrome/close 检查全部通过，真实账本为 1 主控 + 1 执行会话 + 7 任务；已查看展开和窄窗口概览截图。结果记录在 runtime-verification.json 的 latest_double_click_verification；本轮仅桌面展示投影改变，未重跑 Python 套件或调用模型。

## 父子 Agent skills

- 源码 `skills/conductor-parent` / `skills/conductor-worker`；合同维护源 `docs/AGENT_PROTOCOL.md`，schema 以 `conductor/schemas` 为准。`scripts/sync-agent-skills.py` 导出可独立分发的 references；没有给运行时增加未经支持的通信字段或新的调度接口。
- 复用 `tests/test_schemas.py`：`.venv/Scripts/python.exe -m pytest tests/test_schemas.py -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/skill-contract-final`，**16 passed**。验证示例 JSON、MCP 入参、合同导出、实际隔离状态机中交付不直接解锁下游、独立验收后才解锁。
- 两个 skill 通过 skill-creator 的 `quick_validate.py`；校验依赖 PyYAML 仅位于忽略的 `.run-data/tools/skill-creator-deps`，没有新增应用运行依赖。独立演练产物隔离在 `.run-data/tests/0.2.0/skill-forward`；不派发真实 DSH 或调用模型。
- 独立 Agent 按技能演练通过：真实文件/SQLite/Python 校验，上游 accepted 后才派发并验收下游；另一份未完成交付即使 runtime=completed，仍因 false checklist 被拒绝为 rework，下游保持 pending。执行端为 MemoryHerdrBackend；报告与逐步记录在上述隔离目录，不计为真实 DSH/模型验收。
- 两个 skill 已安装到本机 `C:/Users/Kirig/.codex/skills/`，每个目录 5 个文件均与仓库源码 SHA-256 一致，安装副本再次通过 quick_validate；安装记录在 `.run-data/tests/0.2.0/skill-installation.json`。没有修改 DSH 原生技能目录或其他 Harness 配置。


## 全局 Codex MCP（2026-10-23）

- 源码为 HEAD a8cbf15 加本次及并行工作区改动。复用 test_mcp_stdio、test_multi_brain、test_adapters、test_schemas；最终全局入口/身份绑定、DSH 安装升级、多项目并发及合同检查 38 passed、1 skipped（Herdr 实机未启用），输出 global-mcp-verified；包含全局模式不能静默忽略只读限制。此前输出 global-mcp-final/global-mcp-upgrade 保留用于定位。没有新增独立 suite，也没有运行 GUI 或模型。
- 直接从系统 sandbox Temp 运行 Node 入口曾因 Windows rename EPERM 失败；原 pytest 入口把 TEMP/TMP 定向到自己的项目测试目录后全部通过。没有改变产品权限或绕过原生审批来使夹具通过。
- 实际用户级 Codex 配置已注册全局服务器，并备份旧配置；本仓库固定项目覆盖已移除。按安装后的 command/args/cwd 启动两个真实 MCP 子进程，实际完成 initialize/tools/list/connect/graph_get 和换绑拒绝，工具数 21；记录在 `.run-data/tests/0.2.0/global-installed/result.json`。配置验证不代表当前 Codex 聊天已经重载工具目录。
- 现有 DSH Desktop 插件已备份升级并启用 autoDiscover；相同原生进程 PID 51852 的 owner 已变化、presence 心跳恢复且原父会话仍在线，证明插件热加载。双项目派发/错误父会话拒绝/全局并发上限由原生 Host 夹具覆盖，本次没有向游戏项目派发任务，也不计为真实跨项目模型验收。
- 两个已安装 Codex skill 已同步合同修订 2，5 个文件分别与源码一致。全局配置与 skill 备份位于用户 Codex backups，插件升级备份位于现有 Desktop profile 的 .plugin-manager/conductor-backups；不清理业务账本或旧证据。


## 模型繁忙与配置恢复（2026-10-23）

- 基于 HEAD a8cbf15 加当前未提交工作；按用户异常交接文档核实 busy 守卫、配置缓存、脏基线、effort 临时补丁和重试计费边界。复用既有 test_mcp_stdio、test_fsm_integration_mock、test_workspaces、test_idempotency、test_adapters / desktop-plugin.test.mjs、test_multi_brain、test_schemas 与 test_panel，没有新建独立测试套件。
- 统一完整入口：`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/recovery-verified`，**91 passed、1 skipped**。Herdr 实机未启用；DSH 故障注入使用原生 Host 夹具，不调用真实模型。此前 recovery-full 的 85 passed、2 failed、1 skipped 中两例为沙盒禁止 loopback 的 WinError 10013，保留失败现场；允许本地 HTTP 后完整复验通过，没有放宽原生 DSH 权限。
- 行为覆盖：已排空 failed 可换路由且释放 claim；取消遇原生 failed 仍完成排空；未知/审批/未排空拒绝改配与重派；精确 provider/model 冷却、其他路由继续执行、退避到期后原路由恢复；原始 503/嵌套 403 错误保留；独立重试预算、旧任务零额度、明确追加授权和审计、相同 request_id 不重复创建 attempt；磁盘/生效 revision 一致、改配与派发竞争；dirty/untracked/deleted 源码拒绝 HEAD worktree；effort 缺省不声明、明确值透传并核对实际请求头、历史 prompt/选项不覆盖。
- 按真实全局 Codex 配置启动隔离 stdio，发现 **25** 个工具，实际调用新 configure/config_reload，确认身份不变、磁盘与生效 revision 相同；记录在 recovery-installed/mcp.json。两个已安装 skill 已同步合同修订 3，文件校验与 quick_validate 均通过。
- 已审查并备份运行插件的 effort 临时补丁；安装器通过精确旧 SHA 允许收口，默认仍拒绝不明漂移。源码、运行、发布 index.js SHA-256 均为 `609911c9fabfda05b5151a70e56bbfdcf681245e3b09299188d08ddd0762816b`。两个项目确认无排队/活跃桥接尝试后，只重载自有 activation 块，再逐字恢复；两份新 presence 的 plugin_revision 均匹配此 SHA，证明实际加载。证据在 recovery-installed/plugin-reload.json，恢复副本在既有 Desktop profile 的 conductor-backups/2026-10-23T13-49-39.543Z。
- 真实游戏任务前后只读核对一致：首项 failed，仍只有 a1/a2，rework_count/rework_limit=1/1，项目配置和 dsh-options.json 哈希未变。没有创建 a3、增加现有预算、切换模型、恢复 high、办理或冒用 handoff，也没有调用游戏模型。旧任务的额外基础设施重试需要用户明确授权；本次桥接修复不构成该授权。
- 未修改 Qt 界面或重新做 GUI 验收；现有界面可继续观察。已运行 Codex MCP 的代码和工具 schema 有缓存，需要重载连接或重启 Codex 后使用新接口。上游实际容量是否恢复未外发验证，不将夹具恢复写成真实供应商恢复。

## 上游 403 与历史失败重评估（2026-10-24）

- 基于 HEAD a8cbf15 加未提交工作。复用既有 Python / Node suites，新建共享小型分类样本 `tests/fixtures/failure-cases.json`，无新增 runner。完整入口 `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/request-rejection-full`：**116 passed、1 skipped**，64.44 秒；Herdr 实机未启用。HTTP 在允许 loopback 的进程中运行，不调用真实模型。分类样本初次收集缺少 Path 导入，修正后纳入本次全量通过；保留之前诊断输出。
- 明确的 403 / invalid_request_error / request illegal / upstream_code=11140 单独分类为 upstream_request_rejected，必须显式重评估后才能使用已有基础设施额度。普通 403 不放行；503 busy 嵌套 403 保持 busy。Python 与原生插件使用同一份正反例，区分相似错误码与无关数字。
- 回归覆盖旧 state 显式 executor、有审计追加且不覆盖旧文件/原分类、零工具调用/明确排空/无审批、原主控所有权、幂等、配置/证据/分类规则变化使评估失效、拒绝时不扣预算、使用剩余额度且不消耗质量整改次数。真实 stdio 子进程在隔离项目完整执行重评估及准备 retry，不派发到 DSH。
- 按用户全局 Codex 配置启动新 stdio，发现 **26** 项工具并实际调用 `conductor_failure_reassess` 的隔离项目任务校验；有效与磁盘 revision 相同。两个已安装 skill 更新合同修订 4，10 个文件与源码一致且 quick_validate 通过。结果在 `request-rejection-installed/{mcp,skills}.json`；此项不证明已打开的聊天更新了工具缓存，原主控使用前须重载 MCP 连接。
- 插件已备份升级。源码、运行及发布副本 SHA-256 均为 `56ac041a12f7c396106d8fcf0c54ddb01c1e516cbf68f93e06bbe1888288534a`。确认两个项目无排队/活跃尝试后，仅切换自有 activation 并逐字恢复，两份新 presence 的 plugin_revision 均匹配，见 `request-rejection-installed/plugin-reload.json`。备份位于当前 DSH profile 的 `.plugin-manager/conductor-backups/2026-10-23T16-10-03.617Z`。
- 游戏项目升级前后只读对比一致：首项 failed，仍只有 a1/a2/a3，infra_retry_count/limit=1/2、rework_count/limit=1/1；配置、dsh-options、a3 state/error、历史 prompt/runtime 哈希未变。未在游戏账本写入评估、追加额度、创建 a4 或调用模型。证据见 `request-rejection-installed/live-preserved.json`。上游 403 的真实成因和恢复情况尚未验证；本轮没有改 Qt 或重做 GUI 验收。

## 作废任务的旧依赖边（2026-10-24）

- 用户明确选择“旧任务已作废，替换或撤销它的依赖边”。新增 conductor_dependencies_update；取消仍不等于 accepted，plan_apply 保持增量语义。复用已有 test_dag、test_multi_brain、test_fsm_integration_mock、test_mcp_stdio、test_panel 和共享构造器，无新 suite、runner 或原生模型调用。
- 最终完整统一入口 `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/dependency-full-final`：**133 passed、1 skipped**，83.24 秒。Herdr 实机未启用；本地 HTTP 在正式允许 loopback 的进程中执行。此前 dependency-verified 为 130 passed、1 failed、1 skipped、2 deselected，失败来自新增排空测试写死模拟 worker 名；改用实际 worker 后，dependency-guards-final 66 passed、2 deselected，再完成上述全量通过。失败现场暂留，不用历史绿灯覆盖本轮结果。
- 覆盖真实 SQLite 跨连接的 expected_blockers 并发冲突、修改与派发竞争、环/不存在/新增取消前置的整体回滚、只读与双方所有权/交接、活跃/取消排空/原生审批/未知/待消费请求拒绝、已有 attempt 或占位冻结。原生夹具确认旧取消任务即使有 76 次工具调用，排空后也能撤销依赖，不套用零调用的失败重试规则。
- 替换后未验收仍阻塞、completed 仍阻塞、accepted 才解锁；其他硬边和软边保留，旧任务/尝试/额度不变。明确撤销全部前置才以空集合解锁；无新 attempt 或自动派发。真实 stdio 验证更新、幂等回放、进程重启后审计与图仍保持；工作台投影随当前图更新并保留取消任务展示。本次未构建或进行可见 Qt 窗口验收。
- 按当前全局 Codex 配置启动真实隔离 stdio，**27** 项工具及新接口任务校验通过。父子技能已安装为合同修订 5，10 个文件与源码一致，两个 quick_validate 和导出漂移检查通过。备份在 `C:/Users/Kirig/.codex/backups/conductor-skills-20261024T003543Z`；证据在 `.run-data/tests/0.2.0/dependency-installed/{mcp,skills}.json`。Python 使用既有 editable 安装；已有聊天仍须重载 MCP 连接以刷新代码/工具目录，不需要重载活跃 DSH 插件。
- 只读现场确认 game task02 同时依赖旧 cancelled task01 和新 running 的 session99 任务，target_attempt_count=0；旧 a4 drained=true、无审批、native_tool_calls=76。详情在 dependency-installed/live-diagnosis.json，准确调整请求见异常交接 §15。本聊天没有原游戏任务所有权，未冒用原父聊天、修改游戏图或预算；由原主控重载 MCP 后显式提交。真实新任务的进度/代码质量不属于本轮桥接验收。

## Conductor 服务自重启（2026-10-24）

- 基于 HEAD a8cbf15 加当前未提交改动；维护既有 test_mcp_stdio、test_panel、test_adapters 所调用的 Node suite 和原生 GUI smoke，无新测试 runner。新增 runtime.py 管理项目重启信号，mcp_supervisor.py 保留 stdio 并重建业务工作进程；Rust 专属后端在同一运行句柄内重启，Qt 设置页提供按钮、忙碌/失败反馈和重连。
- 完整入口 `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/restart-full-final`：**141 passed、1 skipped**，85.67 秒；Herdr 实机未启用，HTTP 在允许 loopback 的进程执行。之后为 supervisor 增加异常隔离及非法调用不关闭连接的断言，原 stdio suite 最终复验 **14 passed**（restart-transport-final，19.94 秒）；可选审批客户端的端口/令牌轮换补验仍由原 test_desktop_plugin_lifecycle_in_mock_native_host 运行，最终 **1 passed**（restart-approval-rotation-final，9.17 秒），其中包含整套 Node 插件/安装升级回归。不调用真实模型。
- 真实 stdio 覆盖工作 PID 更换、外部连接保留、原主控/项目/访问权限完全匹配、成功重启 request_id 幂等、磁盘新增业务工具代码生效及通用调用按新 schema 校验、只读不可写、禁止控制工具递归调用。旧原生审批 fingerprint/状态、尝试数量和证据文件保留；重启不自动派发、取消或追加次数。当前配置漂移仍先过 config_reload 守卫，有活动/审批时不能借重启改配；错误启动保留连接且可修复后重试，工作进程退出也不重放未知业务操作。项目信号只更新已绑定该项目的连接。Windows 实际业务工作进程使用原解释器/导入路径，避免只管理 venv 启动器而遗留子进程。
- Rust/Qt Release 构建、部署通过；app 与 build EXE SHA-256 一致：`aa3d62a260927fa24cb9d92cacd487599da7d66c9cba87959dbd8624c15400d9`。真实项目和多状态/待审批夹具都用现有 smoke 加 --smoke-restart 实际点击按钮；新后端 PID 匹配服务 PID，任务状态/次数、选择保留，自动重连。原工作台、两级折叠、图标、依赖点击、窗口命中、最大化/还原/最小化和焦点反馈检查全部通过。实际查看 restart-settings.png；这不等于用户人工接受界面。
- 端到端按当前全局 MCP 配置连接真实 Bridge 项目，再由桌面按钮触发：supervisor PID **35296** 不变，工作进程 **35336 → 18832**、桌面后端 **50600 → 28388**，身份和业务快照不变；GUI 正常退出 0。记录在 restart-installed/mcp-desktop.json；图像及汇总在 `.run-data/ui/0.2.0/restart-main/` 和 restart-fixture/。首次诊断在 Qt 尚未完成写出 JSON 时提前读取，导致诊断脚本失败；改为等待窗口正常退出后读取，上述端到端完整通过。旧日志和诊断恢复文件保留，不将第一次诊断算作通过。
- 全局新连接发现 **30** 项工具，包含 conductor_restart、conductor_runtime_tools、conductor_runtime_call；现有全局配置无需修改。父子技能同步为合同修订 6，10 文件与源码一致、quick_validate 和导出检查通过，备份在 `C:/Users/Kirig/.codex/backups/conductor-skills-20261024T030013Z`。首次从没有 supervisor 的旧连接升级仍需重连一次，之后业务工作进程更新无须重启 Codex；supervisor 自身升级和 DSH 插件升级仍需各自处理。
- 可选 approval-client 每次重新发现服务；等待同一 approval 时只恢复暂时断连和确实轮换的令牌，仍校验 fingerprint/期限/取消，不自动批准或重放原生工具。升级器现会备份同步该 helper。因真实 DSH 任务仍在执行，本次没有部署/热加载该可选 helper 或重载 DSH 插件；安装副本的原生执行逻辑保持原状。该 helper 供用户后续审批插件使用，不把源码夹具通过写成实际原生审批插件已接通。
- 已重新打开普通工作台；正常窗口与后端的只读核验见 restart-installed/normal-launch.json。仅对确认为死 PID/离线端口的过期发现文件做了保留移动，活服务均保留。未操作游戏项目账本/模型/任务、未暂存提交、未重打旧 wheel/tgz；本机使用现有 editable Python 安装和本次部署的原生 EXE。

## Cursor 主控与取消恢复（2026-10-24）

- 受影响套件复用 test_mcp_stdio、test_fsm_integration_mock、test_schemas、test_adapters、test_multi_brain。命令：`.venv/Scripts/python.exe -m pytest tests/test_mcp_stdio.py tests/test_fsm_integration_mock.py tests/test_schemas.py tests/test_adapters.py tests/test_multi_brain.py -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/cursor-parent`。结果 **118 passed、1 skipped**，67.78 秒。跳过项是既有 Herdr 实机检查，本次未设置 `CONDUCTOR_HERDR_LIVE`。没有调用模型，没有改游戏账本。
- 全局工具目录现为 **32** 项，新增 `conductor_resume`。`host=cursor` 与省略 host 的 Codex 绑定互相拒绝切换。Cursor 新任务的默认验收者是 `cursor:default`，审查简报回到父聊天。已取消且原生排空的恢复不增加 infra/rework 次数，不自动派发，派发仍使用恢复时冻结的 DSH 父会话。未排空、待审批、待消费请求、原生仍为 failed，以及其他写入者占用单写槽时拒绝恢复。
- 父子 skill 合同修订 7 已同步到仓库 references，并安装到 `C:/Users/Kirig/.codex/skills/`，每个目录 5 个文件与源码 SHA-256 一致。备份在 `C:/Users/Kirig/.codex/backups/conductor-skills-20261024T091714Z`。schema 合同复验 **27 passed**。用户级 Cursor MCP 已注册 conductor，原 obsidian 服务器保留；备份在 `C:/Users/Kirig/.cursor/backups/conductor-20261024-171545-9976279b`。当前已打开的聊天须重载 MCP 后才能发现新工具。全量 pytest 与真实 DSH 派发未在本轮执行。随后 Cursor 首次拉起时，工作进程用 `repr(sys.path)` 把可编辑安装的 finder 收成无效路径，父进程报工作进程中断。已改为只传递真实字符串路径并带上仓库根；`tests/test_mcp_stdio.py` 中路径检查、固定项目握手和全局绑定 **3 passed**，输出 `.run-data/tests/0.2.0/cursor-parent-launch`。已连接的 Cursor 进程要再重载一次才会加载这个修复。

## 一键重启并重载 MCP（2026-10-24）

- 桌面底部新增「一键重启」。它重启桌面后端，并向当前项目写入工作进程重启信号；同时只改已注册 Conductor 条目的 `CONDUCTOR_MCP_RELOAD`。Cursor 的 `mcp.json` 与 Codex 的 `config.toml` 中其他服务器的配置值保持不变。设置页原按钮仍只更换工作进程并保留现有 stdio 连接。DSH 插件不重载，任务和审批不自动处理。
- 复用 `tests/test_panel.py`。命令：`.venv/Scripts/python.exe -m pytest tests/test_panel.py::test_one_click_reload_bumps_conductor_configs_and_preserves_other_servers tests/test_panel.py::test_desktop_plugin_and_human_scopes tests/test_schemas.py -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/mcp-reload`。结果 **29 passed**。其中包含只读/插件令牌与浏览器 Origin 拒绝、同一 request_id 不重复改代次、损坏的 mcp.json 不改写，以及夹具里的其他服务器密钥保留。没有调用模型，没有改用户主目录或游戏账本。
- 已重新构建并部署桌面 Release。用临时项目和临时 `CURSOR_HOME` / `CODEX_HOME` 运行 `--smoke-reload`，进程退出 0。底部按钮实际点击后，桌面后端 PID 由 18836 变为 49568；状态为已请求 Cursor 重新加载 MCP，并更新了 Codex 配置。夹具中的 Conductor 代次两边一致，其他服务器条目仍在。截图与回执在 `.run-data/ui/0.2.0/mcp-reload/`。这不等于用户人工接受界面。用户自己的 Cursor `mcp.json` 没有写入 `CONDUCTOR_MCP_RELOAD`。

## 重启改动独立复查（2026-10-24）

- 当前未提交工作区的完整套件：`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/cursor-review-current`，155 passed、1 skipped、3 failed（139.33 秒）。三个失败均为 test_panel HTTP 连接的沙箱 WinError 10013。
- 在允许 loopback 的上下文仅复验 `tests/test_panel.py`，沿用以上参数并改用 `--basetemp .run-data/tests/0.2.0/cursor-review-panel`，8 passed（4.09 秒）。未重跑其余已通过套件，跳过项为现有 Herdr 实机检查。
- 另在隔离目录复现失效发现文件阻止启动、第二宿主配置损坏导致部分改写、A/B/A 请求重复执行三项缺陷。结果位于 `.run-data/tests/0.2.0/cursor-review-current/manual-5sakqzbo/`，发现和后续回归归属记录于[异常交接文档第18节](Conductor异常交接-2026-10-23.md)。未新增永久套件或独立 runner，也未改业务代码、真实宿主配置、游戏账本或调用模型。上述缺陷未因现有套件通过而记为已修复。
- 本轮未重新构建桌面或验证可见窗口、真实宿主 MCP 重连、真实 DSH 派发与审批。此前 GUI smoke 证据维持原有适用范围。

## 重启及 DSH 进度修复（2026-10-24）

- 沿用既有 test_panel / test_mcp_stdio / test_adapters 和由 pytest 调用的 desktop-plugin.test.mjs。补充崩溃恢复、第二宿主失败、交错请求重放、脱敏原生工具配对、运行中进度与审批/终态保持；安装兼容覆盖并入原离线安装测试。没有新套件、共享样本副本或独立 runner，也没有退役现有覆盖。
- `.venv/Scripts/python.exe -m pytest tests/test_panel.py tests/test_mcp_stdio.py -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/restart-repair-runtime-final`：30 passed（26.67秒）。前次运行一项HTTP连接遇到WinError 10053，复验通过；并发请求断言已对齐原有effect_unknown语义，没有为此修改既有幂等策略。
- 当前核心修改后的全量入口采用 `--basetemp .run-data/tests/0.2.0/restart-repair-full`，在允许loopback的上下文运行：163 passed、1 skipped（119.85秒）。跳过现有Herdr实机检查。随后安装器兼容旧版缺少可选审批客户端的收口，复用 `tests/test_adapters.py::test_desktop_plugin_lifecycle_in_mock_native_host`，输出 `restart-repair-plugin-final`：1 passed（14.79秒）。
- 原生已部署桌面运行现有 `--smoke-reload`，临时 `CURSOR_HOME` / `CODEX_HOME` 指向 `.run-data/ui/0.2.0/restart-repair/` 下的夹具；退出0、后端32596→22912、窗口可见且加载7项夹具任务，回执和截图在同目录capture。Rust/Qt未改，无需重新构建。本轮仍未验证真实宿主模型调用或真实提权审批。
- 已在无未排空执行时升级并重载原生DSH插件，两项目报告新revision；证据在 `.run-data/tests/0.2.0/restart-repair-installed/plugin-reload.json`。模型执行行为由模拟宿主验证，真实任务中的新进度尚待后续实测。没有派发游戏任务或修改游戏源码。具体变更与安装备份见[交接文档第19节](Conductor异常交接-2026-10-23.md)。

## 异常恢复机制收口与真实游戏派发（2026-10-24）

- 继续维护 test_fsm_integration_mock / test_idempotency / test_adapters 及其原 Node 生命周期入口，新增或扩充审查失效后重新验收、原执行未排空拒绝整改、整改失败原子回滚/跨连接竞争、派发前取消及恢复。复用原 fixture，无新套件、依赖或数据库表。
- 复现输出 `recovery-audit-before`（5项失败）、`recovery-queued-before`（1项失败）；Node 队列取消复现确认缺少空审批列表。直接使用沙箱 TEMP 时一次Node目录重命名遇到EPERM，未将其记作产品缺陷；将TEMP限定到现有测试根后确认了真实契约失败。
- 受影响最终套件：`.venv/Scripts/python.exe -m pytest tests/test_fsm_integration_mock.py tests/test_idempotency.py tests/test_adapters.py -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/recovery-audit-final`，83 passed、1 skipped（64.28秒）。
- 最终完整入口使用 `--basetemp .run-data/tests/0.2.0/recovery-final-full`，在允许loopback上下文运行：169 passed、1 skipped（122.96秒）。跳过的仍为未启用的Herdr实机检查。此前的 `recovery-audit-full`（168 passed、1 skipped）为派发前恢复修复之前的中间结果，不替代最终门禁。
- 新插件已备份更新并热加载；当前MCP工作进程重启后保留游戏绑定。正式 DSH 游戏尝试a3的实际工具调用、返回及进行中工具信息已通过原 status/wait 读到；有效模型agent2/ds-4.1-f，未声明effort。安装及真实观察在 `.run-data/tests/0.2.0/recovery-installed/`，详细事实见[交接文档第20节](Conductor异常交接-2026-10-23.md)。游戏代码、Unity门禁及Player验收仍需独立验证，不能用桥接测试通过代替。

## 桥接基础框架与SG真实闭环（2026-10-24，未运行Unity）

- 复用现有分类共享样本、test_adapters、test_fsm_integration_mock、test_mcp_stdio及Node插件生命周期套件。补充绝对reset_at秒/毫秒和过期限额、旧失败只读派生退避、零工具配置失败恢复、不同provider/model的退避隔离，以及Windows原子rename两次短暂占用后的启动/不重派验证；无新套件、依赖或数据库表。
- Python离线构建：`python -m pip wheel . --no-deps --no-build-isolation --no-index --no-cache-dir --wheel-dir .run-data/packages`。将本次进程TEMP/TMP设置到 `.run-data/packages/build-temp`；系统沙箱TEMP的首次pip写入被拒绝，未修改ACL或安装依赖。DSH包用 `npm --cache .run-data/npm-cache pack ./plugins/conductor-dsh --pack-destination .run-data/packages --offline`。
- 新增在原stdio suite中的wheel验收，设置 `CONDUCTOR_WHEEL` 为本次wheel绝对路径；隔离解包后实际启动MCP，验证资源、32工具目录、绑定、模拟派发、交付、父侧验收、重启保留绑定/状态。不设置该变量时跳过此构建产物检查，不自动重打包或调用模型。
- 最终完整入口：`$env:CONDUCTOR_WHEEL = (Resolve-Path .run-data/packages/agent_bridge-0.2.0-py3-none-any.whl).Path` 后执行 `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/foundation-release-verified`。允许loopback上下文结果 **178 passed、1 skipped，120.36秒**。跳过现有Herdr实机检查。此前foundation-release-final的177 passed/1 skipped/1 failed是Windows短暂占用修复前结果，已保留；定向注入两次EPERM复验通过后再运行上述最终全量。
- `scripts/build-desktop.ps1 -Deploy` 成功；现有GUI `--smoke-restart --smoke-reload` 在临时项目/宿主配置运行，退出0，保留任务和选择，后端52140→58408，再58408→60208。结果 `.run-data/ui/0.2.0/foundation/`，未改用户真实Codex/Cursor配置，未触发真实审批。
- 实际DSH独立桥接任务 `bridge-foundation-live-20261024-a4` 使用agent2/deepseek-v4.1-flash-sg（显示名称Deepseek-V4.1-Flashsg）完成9次工具调用及标准交付，父侧独立核对55字节nonce、SHA256、原生pwsh、schema和受保护文件，正式accepted，独立需求done。游戏P1未验收且未派发下游。证据 `.run-data/tests/0.2.0/foundation-installed/live-review.json` 及该attempt的parent-review.log。
- 最后仅热加载Windows原子写入修复，两个实际项目presence都报告当前源码revision。真实模型任务的revision与最后部署revision分别保留，不把夹具中的占用注入当成真实模型故障。当前wheel/tgz/桌面哈希及源码/资源一致性在 `.run-data/packages/package-verification.json`。真实提权审批仍未触发；现有审批夹具通过不代表真实原生提权执行已联通。详细故障和恢复顺序见[交接文档第21节](Conductor异常交接-2026-10-23.md)。
