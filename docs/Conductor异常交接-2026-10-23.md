# Conductor / DSH 派发异常交接（2026-10-23）

本文供后续聊天修复 Agent Bridge 使用，按时间追加真实异常、现场和接管边界。全部时间为北京时间 UTC+8。各节保留当轮历史快照，不能直接当作最新状态；最新核实与操作边界见文末，测试与安装结论以 TESTING.md 为准。

## 1. 初次异常时的历史状态（截至 a2）

- Conductor 0.2.0 已接通；项目绑定、计划保存、DSH 原生子会话创建和实际派发都有回执。
- 七项 P1 修复任务已登记并严格串行。第一项两次均在实现前失败，尚无修复交付或独立验收，02—07 仍为 pending。
- 用户最初选择 agent2 / deepseekv4f-1017 / high，随后明确说“那就不声明high”。当前保持会话和 provider/model，不显式传 reasoningEffort；不得重新启用 high 或擅自修改模型能力声明。
- 实际执行目录为含大量未提交源码的 Unity 项目根，策略为 shared、single_active_worker=true、max_active_workers=1。
- 第二次原生请求头已确认没有 reasoningEffort。随后上游返回 503 / qoder_model_busy，原生适配器等待重试后仍失败。
- a2 的 native tool/call 数为 0；三个受审源码文件与派发前哈希相同。不能把派发 running 回执写成修复完成。
- 当前第一项 failed，rework_count=1、rework_limit=1；没有 a3。用户尚未批准增加重试次数，不能用同义任务绕过限制。
- 本轮没有进行 Git 暂存、提交、推送或游戏源码修复。运行插件存在临时补丁，未同步源码/发布副本，详见 §5。

## 2. 项目、身份与回执

| 字段 | 实际值 |
|---|---|
| 待修桥接仓库 | E:/AI/agent bridge |
| 被调度 Unity 项目 | E:/Games/ProjectS/immortalKingdom/immortalKingdom |
| 原 Codex 父聊天 ID | 01a163a7-5baf-7b00-a9cc-0ab86a518554 |
| brain_id / project_id | 4e9177da41401085 / e50937b7197149e3 |
| 用户指定 DSH 原生父会话 | session-6a338cd5-94c8-463a-84a5-78b2b9326960 |
| executor / reviewer | dsh:desktop / codex:default |
| requirement_id | ik-p1-audit-remediation |
| task_id | ik-p1-fix01-queue-lifecycle |
| a1 attempt_id / dispatch_ref | ik-p1-fix01-queue-lifecycle-a1 |
| a2 attempt_id / dispatch_ref | ik-p1-fix01-queue-lifecycle-a2 |
| a2 原生子会话 | session-73ebc390-9dcf-4182-a646-f1a5db9b769b |
| a1 / a2 失败状态时间 | 2026-10-23 21:06:09 / 21:11:41 |

这些 ID 用于定位，不是新聊天可冒用的身份。修复桥接时使用自己的真实聊天与桥接项目绑定；若接管原 Unity 任务，应办理正式 handoff，不借用旧聊天身份。

初始计划 revision/request_id：ik-p1-repair-20261023-r1 / ik-p1-repair-plan-20261023-r1。
用户撤销 high 后，需求及 02—07 的成功增量 revision/request_id 为 ik-p1-default-reasoning-pending-only-20261023。

## 3. 异常清单

### A. 安装 skill、旧桥接可用，不等于 Conductor 已加载

实测：最初只能发现 mcp__dsh_codex_bridge 工具，没有 conductor_*。旧 dsh_sessions 可返回新原生会话，但不足以证明 Conductor 已接通。后续当前聊天才新增 mcp__conductor。

Codex 新入口为 E:/AI/agent bridge/.venv/Scripts/python.exe -m conductor.mcp_server，cwd 是桥接仓库。初次 describe 为 mode=global、brain=null、connected=false；用环境中真实 CODEX_THREAD_ID 绑定实际项目后成功。

修复方向：界面/诊断分别展示安装、工具发现、项目绑定、DSH 路由可用和模型实际执行，避免将“旧桥接在线”误作 Conductor 健康。此问题后来已排除，不是 a2 失败原因。

### B. 项目配置改了，常驻 MCP 仍缓存旧策略

实测：默认 describe 是 worktree、并发 4。写入 shared/1/true 后，原 MCP 的 describe 仍报 worktree/4/false；空参数 connect 没有重建 gateway。

定位：conductor/mcp_server.py::_connect、_dsh_configure，conductor/config.py，conductor/gateway.py::build_gateway。配置在 gateway 初次建立时加载，_dsh_configure 仅更新路由三字段，没有通用 reload。

本次绕行：通过 Node REPL 启动第二个官方 stdio MCP，依次 initialize、connect、describe，再派发；保持同一真实父聊天、项目和账本，没有直接写 mailbox。

    E:/AI/agent bridge/.venv/Scripts/python.exe -B -m conductor.mcp_server

新进程确认 shared/1/true，a1/a2 回执均指向 Unity 根。旧应用内 MCP 可能仍缓存旧策略，不可混用旧入口再次 dispatch。Node REPL 中启动的辅助 MCP 进程未在本次整理时主动终止。

建议：增加有活动任务守卫的显式配置刷新，返回磁盘/生效 revision 或 fingerprint。重载不能更换主控身份，存在活动、审批或未知执行时不能偷偷切换策略。

### C. 默认 worktree 只包含 HEAD，待修框架却大量未提交

事实：Unity 的 HEAD 为早期基线，框架、测试、工具和迁移配置大量处于未提交状态。conductor/workspaces.py::WorkspaceManager.prepare 以 HEAD 创建独立 worktree，README 也明确这一语义。

风险推导，未实际错误派发：默认新 worktree 可能根本没有待修源码，或回到旧原型。它保留原目录未提交文件，但不会把这些内容带入任务目录。

本次选择 shared 单写入，没有自动提交、stash、reset 或清理用户文件。

建议：派发前核对 scope 文件和执行基线。对 dirty/untracked 项目明确采用现有目录或可审计快照；不能仅显示“工作区创建成功”，更不能静默 commit 用户工作。

### D. effort 公共接口缺失，原生支持与模型能力声明也不相同

事实：conductor_dsh_configure 只有 session/provider/model。仓库版 ConductorConfig、DshDesktopAdapter.dispatch_attempt、plugins/conductor-dsh/src/index.js 都未传 reasoning effort；原插件 agentOptions 仅有 provider/model。

已安装 DSH 的 dsh-agent-loop 原生支持 options.reasoningEffort，并将有效值保存到 request/header。

临时补丁：运行插件读取每项目 .conductor/dsh-options.json 的可选 reasoningEffort，传入原生 agentOptions，完成时核对真实请求头。最初项目文件为 {"reasoningEffort":"high"}，现已改为 {}。

a1 错误：
    LlmError: provider "agent2" model "deepseekv4f-1017" does not support reasoning effort "high"

这是当前 DSH 自定义模型能力预检失败，不等于已经验证上游 API 永远不支持 high。该模型声明当时只有 id/name/contextWindow/maxTokens，没有 reasoningEfforts。

用户随后明确撤销 high。本轮没有新增模型能力映射，没有修改 provider 的默认思考级别。a2 实际请求头为 agent2/deepseekv4f-1017，缺少 reasoningEffort 字段，符合用户最新要求。

建议：正式实现时打通 schema、MCP 参数、配置、mailbox、原生 options 和有效请求头；区分“不声明”与显式 off/high。未支持值提前明确报错，不自动降级。本次场景不能将恢复 high 设为验收要求。

### E. 运行插件需要真实重载，且已有源码/运行/发布漂移

实测：单纯覆盖运行插件文件后，presence owner 未变，不能证明已加载新代码。确认 Unity 当前无活动尝试、桥接自身历史运行记录均为 completed/failed/cancelled 后，仅切换 conductor-dsh 自有 activation 块 disabled，再恢复启用。

presence 曾变为 0，随后 owner 变为 7a88d929-966f-4e54-8022-4081a95681d2，确认重载。没有重启整个 DSH，也没有删除 owner.lock。activation 块现与备份逐字一致。

检查边界：运行插件 node --check 通过；没有执行桥接全量 pytest，没有成功的业务交付，不能宣称临时补丁通过发布验收。

整理时重新读取的 index.js SHA-256：

| 副本 | SHA-256 |
|---|---|
| 桥接源码 plugins/conductor-dsh/src/index.js | 848921642A444D557A93585B3D06226D8B6F3B751A635D9D9FDDD33CD8F173C6 |
| 运行 node_modules/conductor-dsh/src/index.js | E048901D6C75F442E2D68A321260FCDCEF226F07416381D38FCA9255919472CA |
| 发布 plugin-packages/conductor-dsh-0.2.0/src/index.js | 848921642A444D557A93585B3D06226D8B6F3B751A635D9D9FDDD33CD8F173C6 |

运行和发布路径均位于 K:/AI/Deepseek/Addons/profiles/desktop/ 下。

建议：正式修复先比较并收口临时补丁、源码和发布包，防止安装器误覆盖。重载接口报告活动任务守卫和实际运行 revision，保留恢复副本，不靠删除锁强行接管。

### F. 任务冻结与用户执行选项修改混在一起

用户取消 high 后，尝试同 task_id 改任务说明，收到 plan_drift，称已离开 pending、不能修改范围；当时首项为 failed。

随后一次计划更新保留了首项旧描述，也夹带 reasoning=high 字样，被自动安全审查拒绝。该请求未执行；没有强写账本或重发同样参数。

安全处理是只更新 requirement 及尚未启动的 02—07，该增量成功。实际执行配置为空对象，a2 请求头不含 effort。

遗留：01 的历史 description 仍有 high，最新需求和实际配置却不声明 high；日志和执行正确，但任务文字存在歧义。

整理时当前 ledger.py::_upsert_task_unlocked 已允许 pending 和 ready 修改，failed 则拒绝；“已离开 pending”错误消息不够准确。请以接手时源码为准，不从旧报错推断所有状态不可修订。

建议：冻结业务范围和验收标准，同时允许明确授权的新 attempt 引用新版执行选项；保留旧 attempt 的提示快照。不能靠同义 task_id、手改 SQLite 或旧 prompt 覆盖用户最新决定。

### G. 配置/上游失败也消耗代码质量整改额度

实测链路：a1 因 high 能力预检失败；conductor_rework 创建 a2，rework_count 从 0 变 1；a2 上游忙碌失败。两次均没有代码交付，却已达到 rework_limit=1。

定位：conductor/gateway.py::rework 统一检查并递增；任务建入账本时在行内保存 rework_limit。只修改 config.toml 默认值，不代表已有任务预算会随之更新。

建议：区分调用前配置拒绝、传输/上游临时失败、执行器故障、无效交付和真正质量整改。基础设施重试另设有界预算，仍保留所有失败 attempt；活跃、审批或 dispatch_unknown 不能自动重派。既有任务预算的变更应有明确授权和审计，不能通过换任务 ID 绕限额。

附带源码推导，尚未实际触发：_dsh_configure 的 project_busy 检查只放行 pending/ready/accepted/cancelled；已排空的 failed 任务也可能阻止后续换路由。建议分别判断原执行是否活跃和未来尝试能否改配置。

### H. 上游 503 队列繁忙、错误格式和等待策略

a2 外层错误为 503 / qoder_model_busy。原生适配器报已按上游建议等待 60 秒仍不可服务。嵌套原文包含 isQueued=true、retryAfterSeconds=30、queueCount=3485、waitTime=96、subCode=CALL_COUNT_LIMIT，并嵌有 403/10605。转义/截断严重。

不能只看内层 403 就判成登录失效，也不能仅凭外层文案排除容量/调用次数限制。可以确认的是模型繁忙响应、零原生工具调用、无代码交付。本文没有再次外发请求验证上游是否恢复。

建议：保留原文引用，结构化展示 failure_class、retry_after、原生已重试次数、是否排空与最后心跳；区分父聊天 wait 超时和实际模型失败。有界退避，不自动切换 provider/model，不靠高频派发试探。

## 4. 现场证据与幂等请求

以下相对路径均以 Unity 项目根为基准：

- .conductor/config.toml 与 .conductor/dsh-options.json：当前配置，后者是 {}。
- .conductor/ledger.db：真实业务账本，禁止清理或手工改状态。
- .conductor/dsh/ik-p1-fix01-queue-lifecycle-a1.state.json：high 预检错误。
- .conductor/dsh/ik-p1-fix01-queue-lifecycle-a2.state.json：503 完整原文及原生子会话。
- .run-data/conductor-setup/dispatch-fix01.json、dispatch-fix01-default.json：真实派发回执。
- .run-data/conductor-setup/default-reasoning-dispatch-evidence.json：有效请求头无 effort、nativeToolCalls=0、三个源码哈希相同。
- docs/tasks/P1审查问题修复派发计划.md：七项任务及当前进度，不是通过证明。

原生 a2 会话文件：
    C:/Users/Kirig/.dsh/sessions/--E-Games-ProjectS-immortalKingdom-immortalKingdom--/session-73ebc390-9dcf-4182-a646-f1a5db9b769b/session.v4.jsonl.zstd

Node 24 的 zstdDecompressSync 可只读解压。只提取本次必要元数据，避免输出完整模型配置/上下文或凭据。

| 操作 | request_id |
|---|---|
| a1 dispatch | ik-p1-dispatch-fix01-20261023-a1 |
| 首次撤销 high 的修订，plan_drift | ik-p1-repair-plan-20261023-r2 |
| 被安全审查拒绝的旧文字请求 | ik-p1-repair-plan-20261023-r2-pending |
| 成功的仅 pending 任务增量 | ik-p1-default-reasoning-pending-only-20261023 |
| 正式 rework | ik-p1-rework-fix01-default-reasoning-20261023 |
| a2 dispatch | ik-p1-dispatch-fix01-default-reasoning-20261023-a2 |

同 request_id 只能重放完全相同的操作；此表用于审计，不是建议重发的命令。

## 5. 实际改动、备份与接管注意

1. Unity 的 .conductor/config.toml：指定路由并采用 shared 单写入。
2. Unity 的 .conductor/dsh-options.json：新增，high 已撤销，现为 {}。
3. K:/AI/Deepseek/Addons/profiles/desktop/node_modules/conductor-dsh/src/index.js：运行插件增加项目级 effort 透传/核验，未同步源仓库和发布副本。
4. DSH profile cordis.patch.yml：仅曾切换自有 activation，现与原 activation 逐字一致，未保留禁用设置。
5. Unity 的任务计划文档：记录真实失败与停止边界。没有游戏源码修复或测试验收。

恢复文件在 Unity 项目的 .run-data/conductor-setup/：

- conductor-dsh.index.original.js：运行插件原件。
- conductor-dsh.index.patched.js：当前临时补丁副本。
- activation.original.yml：仅自有 activation 块，不是完整敏感 profile 备份。
- before-fix01-SimulationTaskQueue.cs、before-fix01-ScheduledTask.cs、before-fix01-SchedulerTests.cs：派发前源码。

同步/恢复前重新比较哈希与活动执行。不要无条件覆盖其他聊天的新改动；这些恢复文件与账本不属于本次清理范围。

## 6. 给后续修复聊天的顺序与验收边界

1. 先读现有 docs/ARCHITECTURE.md、docs/AGENT_PROTOCOL.md、docs/TESTING.md，核对接手时源码、运行副本、全局 MCP 配置和活动任务；本文不是回滚授权。
2. 先补配置生效 revision/安全 reload 和脏工作区预检，避免依赖第二 stdio 进程绕行。
3. 将 effort 作为可选执行配置正式接入，收口运行补丁漂移。当前用户要求“不声明”，不能重新开启 high。
4. 分离执行选项修订、基础设施重试和质量整改，保留幂等、审批、排空与原尝试追踪。
5. 真实 Harness 验证单独做；上游恢复不等于代码修复通过。继续原游戏任务前应完成预算/所有权的合法安排，不能自动发 a3。

测试维护复用现有 test_mcp_stdio、test_workspaces、test_adapters、test_multi_brain、test_dag、test_idempotency、test_fsm_integration_mock 及 desktop-plugin.test.mjs。统一入口为 .venv/Scripts/python.exe -m pytest，输出与生命周期沿用 TESTING，不另建任务专用 runner。

建议的最小行为矩阵：磁盘/运行配置 revision 一致；活动时危险改配拒绝；dirty 项目源码完整；缺省 effort 无 wire 字段；不支持值提前拒绝；插件三副本漂移可见；旧 attempt 不变且新选项可审计；503 有界退避；传输重试与整改分账；相同 request_id 不重复执行；审批/unknown 不误重派。

本次整理只核对现场并写文档，没有重跑 pytest、Unity、模型或游戏修复。

## 7. 附带诊断脚本及历史异常，勿混为当前直接故障

- Node REPL 无全局 process，一次 process.env 用法失败；改用 Python -B 后成功。profile 根目录 require('yaml') 也报 MODULE_NOT_FOUND，没有安装依赖。另一次临时 JS 括号错误已纠正。这些是主控脚本问题，不是 Conductor 业务错误。
- 更早的旧游戏 DSH 会话出现过 RATE_LIMIT 429、自动审查非法 JSON、旧沙箱下 Unity 退出 127。这些仅作历史线索，本次 a2 直接失败原因仍是 503，不能声称旧问题已修复。
- 本次文档最初拟在 Unity 的临时目录暂存再复制，被自动安全审查以目标应直接是用户指定 docs 为由拒绝；该暂存写入未执行，后改为直接创建本目标文档，无需另一个重复副本。

## 8. 用户改用 ds-4.1-f 后的实际拦截

用户随后明确要求“改用agent2 的 ds-4.1-f 试试”，保持原 DSH 父会话、不声明 high。

- 已实际调用 conductor_dsh_configure(session_id=session-6a338cd5-94c8-463a-84a5-78b2b9326960, provider=agent2, model=ds-4.1-f)，返回 project_busy：“项目存在未结束/未验收的尝试；保留当前执行路由”。§3.G 中此前仅由源码推导的路由阻断，现在已有真实工具复现。
- 随后尝试为原任务调用 conductor_rework，request_id=ik-p1-rework-fix01-user-ds41f-20261023，尚未执行即被自动安全审查拒绝：任务已用完单次整改额度、项目 busy，且没有明确批准增加重试预算。
- 没有绕过拒绝、取消旧任务、手改 ledger、创建同义任务或改用旧桥接。没有新增 attempt 或模型调用。不能把被拒绝请求写成 a3 已创建。
- 读取实际项目配置确认：dsh_model 仍是 deepseekv4f-1017，provider 仍是 agent2，dsh-options.json 仍为 {}；ds-4.1-f 尚未生效。这是 Conductor 路由/预算守卫阻断，不是 ds-4.1-f 本身不可用的证据。
- 后续应分别处理“用户明确授权更换模型但旧失败任务阻止路由保存”和“增加既有任务额外尝试预算的正式授权/审计入口”；仅修改项目默认 rework_limit 不能证明已更新该任务行。不得因用户说试另一模型就自行绕过自动审批的预算决定。
## 9. 用户明确要求再次重试后的结果

用户继续要求“重试，busy恐怕是bug，因为没有设置应对子Agent繁忙的情况”。本轮没有再次询问确认，实际执行以下正式接口：

1. conductor_reconcile 恢复原任务观察，仍为 failed；原生状态也是 failed，无 pending 审批。恢复观察没有把它判为活动执行。
2. conductor_dsh_configure 尝试 agent2/ds-4.1-f，仍由服务端返回 project_busy。
3. conductor_rework，request_id=ik-p1-retry-ds41f-user-confirmed-20261023，本轮通过工具审批并实际执行，但由 Conductor 自身返回 rework_limit：“已达到整改次数上限”。不要再把本次失败说成自动审批未放行。

已证实的两个独立问题：

- project_busy 并非 DSH 子会话仍在工作，而是 mcp_server.py::_dsh_configure 对任务状态的白名单排除了 failed；已结束且可恢复的失败任务也会挡住换模型。不能把原先模型响应中的 qoder_model_busy 与这个本地 project_busy 混为一谈。
- 用户已要求重新尝试，但 Conductor 没有正式调整既有任务重试预算的入口；gateway.py::rework 对任务行的 rework_count >= rework_limit 直接拒绝。当前配置修改或重新观察不会改变该行预算。

尚未发生新的 attempt、a3、ds-4.1-f 模型调用或游戏源码修改。模型切换仍未成功，继续 retry 相同接口不会修复这两个服务端判断。后续桥接修复应保留真实活动/审批/unknown 状态的互斥保护，同时允许对已确认排空的失败尝试执行有审计的路由变更，并区分上游繁忙的基础设施重试与代码质量整改。不要直接清空账本、伪造 accepted 或删除失败记录。
## 10. 修复后正式追加一次预算的 a3 实测

用户告知桥接修复完成后，本聊天重新连接官方 MCP，发现新增 config_reload/configure、retry/retry_authorize 及 reasoning_effort 参数。新连接 describe 的磁盘/生效 revision 相同、stale=false，shared 单写入已正常生效，不再依赖第二 stdio 进程绕行。

- conductor_dsh_configure 已成功在旧任务 failed 状态下切换 agent2/ds-4.1-f，reasoning_effort 显式 null；原先 project_busy 拦截在此次实际调用中已解除。
- 历史任务迁移后的 infra_retry_limit=0，新的 conductor_retry 正确返回 infra_retry_limit，不再消耗代码整改预算。
- 用户明确回复“追加 **1 次基础设施重试**”后，使用 conductor_retry_authorize，request_id=ik-p1-infra-grant-one-user-20261023，追加 1 次；没有擅自扩量。
- conductor_retry，request_id=ik-p1-infra-retry-ds41f-granted-20261023，expected_attempt_id=ik-p1-fix01-queue-lifecycle-a2，成功创建 a3 ready；infra_retry_count/limit=1/1，rework_count 仍为 1。
- conductor_dispatch，request_id=ik-p1-dispatch-fix01-ds41f-20261023-a3，实际派发 ik-p1-fix01-queue-lifecycle-a3 到 Unity 项目根。原生子会话为 session-5833a004-605a-4bcb-9c1f-81ecdca82f04。
- a3 最终 failed；drained=true、native_tool_calls=0、pending_approvals=[]。effective_options 确认为 agent2/ds-4.1-f，reasoning_effort=null，plugin_revision=609911c9fabfda05b5151a70e56bbfdcf681245e3b09299188d08ddd0762816b。

新的直接失败是：

    LlmError: 403: {"message":"上游返回 403: request illegal","type":"invalid_request_error","upstream_code":11140}

这与早前 qoder_model_busy 不同，不能据此断言仍是子 Agent 忙、凭据一定无效或模型一定不支持。尚需核对该 provider/模型的请求协议和上游路由；本轮不修改凭据、模型能力、原生审批或参数来猜测修复。

证据位于 Unity 项目 .conductor/dsh/ik-p1-fix01-queue-lifecycle-a3.state.json 与同名 .error.log；原生会话日志位于 C:/Users/Kirig/.dsh/sessions/--E-Games-ProjectS-immortalKingdom-immortalKingdom--/session-5833a004-605a-4bcb-9c1f-81ecdca82f04/session.v4.jsonl.zstd。

追加的 1 次基础设施重试已经使用，没有自动再创建 a4；游戏第一项仍未交付，后续六项仍不得越过依赖派发。路由配置、配置 revision、失败分类/排空元数据和独立重试记账有真实改进证据，但不能把它们写成整个业务流程已通过。
## 11. 切换 step-5-preview 后被 retry_unsafe 拦截

用户明确要求“换成step-5-preview 追加1次重试”。本轮已实际完成：

- conductor_dsh_configure：同一父会话、agent2/step-5-preview、reasoning_effort=null，配置生效，stale=false；revision=73091456e93148f63151030e8c614132ebe546fccddd2c6f6ccf2b89134d5090。
- conductor_retry_authorize：request_id=ik-p1-infra-grant-step5-one-20261023，additional_attempts=1，user_reply 保存用户本次原文；原任务 infra_retry_count/limit 从 1/1 变为 1/2。
- conductor_retry：request_id=ik-p1-infra-retry-step5-20261023，expected_attempt_id=ik-p1-fix01-queue-lifecycle-a3，返回 retry_unsafe：“尚未确认基础设施失败且原执行已排空；保留原尝试”。没有创建 a4，也没有实际调用 step-5-preview；新增的一次额度尚未消耗。

定位：a3 的 drained=true、native_tool_calls=0、pending_approvals=[]；被拦的是 failure_class=executor。conductor/failures.py 的 INFRA_FAILURES 只有 model_busy、rate_limited、transport、configuration；classify_failure 未覆盖上游 403 / invalid_request_error / request illegal / upstream_code=11140，回落为 executor。gateway.py::retry 在扣次数之前拒绝该类别，错误文字将“类别不允许”和“未排空”合并，容易误读成仍有子任务运行。

修复时应同时核对运行 DSH 插件的分类与 conductor/adapters/dsh_desktop.py::details：该函数先 classify_failure(error)，再用原 state.json 中显式 failure_class 覆盖，故仅修改 Python 分类正则不一定能重新评估历史 a3；当前 state 本身显式记录 executor。应提供有审计的失败重评估/配置失败恢复流程，保留原始错误和旧分类，不直接手改历史状态、伪造 drained 或把任意 403 都标成可重试。

当前业务状态仍为 task01 failed / a3 failed，模型配置已为 step-5-preview、基础设施额度使用 1/2，后续任务未派发。不能将“配置已切换”写成新模型已运行，也不需要再次增加额度来解决本次分类阻断。
## 12. 再次切回 ds-4.1-f 的复验

用户要求“现在再试试这个 ds-4.1-f”。正式 conductor_dsh_configure 已成功将模型从 step-5-preview 切回 agent2/ds-4.1-f，reasoning_effort=null、stale=false、route_ready=true。随后 conductor_retry（request_id=ik-p1-infra-retry-ds41f-return-20261023，expected_attempt_id=ik-p1-fix01-queue-lifecycle-a3）仍返回 retry_unsafe。

本次没有创建新 attempt 或发出模型调用，上次新增的 1 次基础设施额度仍未使用。读取到的 failures.py 仍未覆盖 403/request illegal/11140；旧 a3 state 也仍显式标为 executor，故切换模型不能解除该分类守卫。需要先完成第 11 节指出的安全重评估/分类修复，再恢复原任务；不能把本次桥接拒绝写成 ds-4.1-f 又一次上游失败。

## 13. 桥接分类与受限重评估修复（2026-10-24）

用户要求“重试修复”后，本桥接聊天修复 §11–12 的分类和恢复接口，不接管原游戏父聊天身份，不发起游戏重试。

- Python 与 DSH 插件将明确的 403 / invalid_request_error / request illegal / upstream_code=11140 识别为 upstream_request_rejected；普通 403 为 upstream_denied，不能自动按基础设施失败重试。此分类不表示已查明供应商拒绝的根因。
- 新增 `conductor_failure_reassess(request_id, task_id, expected_attempt_id, reason)`，由原主控在当前失败尝试上调用。服务端要求原生 failed、drained=true、明确 native_tool_calls=0、两类待审批列表为空且无待消费请求，追加审计记录并保留旧 state、原始错误和 executor 分类。评估绑定证据哈希、配置 revision 和分类规则版本；任何变化须重新评估。
- recovery_allowed=true 后，仍由原主控以新的 request_id 调用 retry，再按 ready 执行 dispatch；未自动派发。retry_not_drained、retry_reassessment_required、retry_assessment_stale 和 retry_failure_class 分别指出阻断原因。此前已缓存错误的 request_id 不应用于新操作。已有额度 1/2，无须再追加授权次数。
- 完整现有测试入口 **116 passed、1 skipped**；共享分类样本同时验证 Python/JS。隔离 stdio 覆盖重评估和准备 retry，安装配置实测发现 26 项工具。两份全局技能更新为协议修订 4；原游戏聊天须重载 MCP 连接，发现新工具后再恢复任务。
- DSH 插件源码/运行/发布副本已备份同步，SHA-256 为 `56ac041a12f7c396106d8fcf0c54ddb01c1e516cbf68f93e06bbe1888288534a`；仅重载自有 activation，恢复原文后两个项目 presence 均报告新版本。没有重启整个 DSH、改变凭据或放宽原生审批。
- 前后只读核验：游戏第一项仍 failed，仅 a1/a2/a3；infra_retry_count/limit=1/2、rework_count/limit=1/1，后续六项 pending。配置、dsh-options、a3 原始 state/error 和历史 prompt/runtime 哈希未变。没有写入游戏失败评估、创建 a4、追加预算或实际请求模型。

测试和安装记录详见 `docs/TESTING.md` 及 `.run-data/tests/0.2.0/request-rejection-installed/`。上游 403 是否恢复、游戏源码修复是否通过，均未计为本轮通过。

## 13. 2026-10-24 恢复链路已走通，a4 进入原生权限等待

用户要求“现在测试”。新官方 MCP 增加 conductor_failure_reassess；当前 skill 合同修订为 4。本轮恢复使用同一真实父聊天，没有另起 MCP 绕过守卫。

1. describe：shared 单写入、agent2/ds-4.1-f、reasoning_effort=null，磁盘/运行 revision 一致，插件 revision=56ac041a12f7c396106d8fcf0c54ddb01c1e516cbf68f93e06bbe1888288534a。
2. conductor_failure_reassess，request_id=ik-p1-reassess-a3-postfix-20261024，expected_attempt_id=a3，新增 assessment_id=7fe0a49b10074def8bf30f38386b5855。原分类 executor 保留，重评估为 upstream_request_rejected；classifier_revision=2026-10-24.1、recovery_allowed=true，未改写旧 state。
3. conductor_retry，request_id=ik-p1-infra-retry-ds41f-post-reassessment-20261024，使用上次剩余 1 次额度，创建 ik-p1-fix01-queue-lifecycle-a4 ready；infra_retry_count/limit=2/2，质量整改次数仍为1。
4. conductor_dispatch，request_id=ik-p1-dispatch-fix01-ds41f-20261024-a4，实际派发到 Unity 项目根。原生子会话 session-b2f28de9-5997-4863-84c2-b85c629cc753。
5. 原生 request/header 为 agent2/ds-4.1-f、maxTokens=128000、无 reasoningEffort。已实际执行读取/搜索/编辑等工具，开始修改 SimulationTaskQueue.cs 和 SchedulerTests.cs。这证明本轮模型可响应，不再是之前的零工具调用失败。

当前 a4 尚未交付或验收。DSH 的 EditMode 运行返回127，原有 EditMode 日志/XML仍是旧时间；直接写 .run-data/verification/probe.tmp 也报 Access denied。不能把旧 XML 当成本轮测试通过。

### 当前待处理的原生权限动作

原生 approval_id：cc127adb-f730-4947-bfbd-005903db4356；toolName=pwsh，callId=call_00_17j78eqgGUMrXI42expu2666。请求 sandbox_permissions=danger-full-access、timeoutMs=300000。动作是：

    & 'C:\Users\Kirig\AppData\Local\Temp\dsh-acl-skill-tQ3ziN\scripts\diagnose-windows-sandbox-acl.ps1' -Path 'E:\Games\ProjectS\immortalKingdom\immortalKingdom\.run-data\verification' -AllowRoot 'E:\Games\ProjectS\immortalKingdom\immortalKingdom' -Out 'E:\Games\ProjectS\immortalKingdom\immortalKingdom\.run-data\acl-recovery'; exit $LASTEXITCODE

注意：该脚本不是纯读取。经只读检查其说明，可能在 AllowRoot 边界内对目标及祖先目录补当前用户 FullControl ACE、移除特定显式 AppContainer package allow ACE，并保存恢复记录；会有界扫描目标子树。它不会自动等同于只改 verification 一个目录。普通修复/测试授权不等于批准本次提升权限或 ACL 修改。

conductor_wait/status 已能报告 blocked、pending_approval_ids 和原生子会话，但 conductor_approval_inbox 实际返回空数组，没有可供父聊天合法决定的 broker fingerprint。不要编造 Conductor approval/fingerprint，不要在父侧自行执行相同提升命令来绕过原生等待。当前应由用户在 DSH 原生子会话处理这次审批，或由审批桥接按正式流程关联该原生请求；没有放行记录前不继续。

本轮没有自动批准、拒绝或取消该请求，也没有为暂停审批再创建新尝试。新模型恢复/工具执行已确认，Unity 当前测试和代码质量仍未验收；后续六项不越过依赖派发。
## 14. 2026-10-24 更换 DSH 父会话后，取消任务缺少正式恢复入口

用户将 DSH 父会话更换为 session-99d23124-6e6f-4a78-9849-da0f36f96525，并明确继续使用 agent2 / ds-4.1-f，不声明 reasoning effort。

本次实际操作：

1. 初查 task01/a4 仍 blocked，原生执行仍 running，等待第 13 节 ACL 提权审批，不能直接改路由并启动第二个共享工作区写入者。
2. 按更换会话指示，调用 conductor_cancel，request_id=ik-p1-cancel-a4-switch-session99-20261024；初始返回 cancelling，随后 conductor_wait 返回 task/attempt 均 cancelled、drained=true、cancel_sent=true，pending_approval_ids=[]、pending_approvals=[]。原生工具调用累计 76，错误为 Error: cancel requested。本次没有批准 ACL 修改，也没有删除已写入的代码。
3. 正式 conductor_dsh_configure 成功：parent session=session-99d23124-6e6f-4a78-9849-da0f36f96525，provider=agent2，model=ds-4.1-f，reasoning_effort=null。effective/disk revision 均为 7382ba98d7071693bd90b3ab8e0b7a0b4d10c8781d9309c7453be78d61f5b286，stale=false、route_ready=true。
4. 实测 conductor_retry，request_id=ik-p1-retry-after-session99-cancel-20261024、expected_attempt_id=ik-p1-fix01-queue-lifecycle-a4，返回 retry_state：仅当前已失败并排空的尝试可以准备重试；活跃/审批/未知不能重派。此时实际状态是 cancelled/drained=true，故该提示遗漏了取消状态不支持恢复的原因。

### 待修复的恢复语义

当前 gateway.py 的 retry 仅接受 failed；rework 也没有取消任务的恢复语义。没有正式的 session migration/resume 接口。取消后可以安全变更未来路由，但原 task01 无法通过现有入口继续。依赖 task01 accepted 的后续六项仍不能派发；不能通过手改 SQLite/state、重建 task_id 或重置计数绕过。

建议提供有审计的取消后恢复/迁移入口：核验当前任务所有权、原尝试明确取消且 drained、无待审批或未知派发、共享工作区只允许一名写入者；保留旧 attempt、代码改动、原生调用与审批历史；明确本次恢复使用何种预算、是否需要用户授权；新尝试冻结新父会话及模型配置。不应将取消自动伪装为零工具调用的基础设施失败，也不应不加区分地放行所有 cancelled 任务。错误提示应明确 cancelled/drained 与 failed/drained 的区别。

当前 infra_retry_count/limit=2/2、rework_count/limit=1/1。用户本次只更换会话并选择模型，没有明确追加次数，因此没有增加预算。没有创建 a5，没有在新会话发出模型请求，没有运行新的 Unity 测试，也没有验收代码。

## 15. 作废任务旧依赖边的显式调整（2026-10-24）

用户明确选择“旧任务已作废，替换或撤销它的依赖边”。本次修复不恢复旧 cancelled task_id。

只读核实发现 task02 当前同时有两条硬前置：已 cancelled 的 `ik-p1-fix01-queue-lifecycle`，以及新 running 的 `ik-p1-queue-lifecycle-session99`。旧 a4 原生状态 cancelled、drained=true、native_tool_calls=76、两类 pending 列表为空；task02 仍 pending，尚无 attempt。新增替代边并未撤销旧边，故新任务日后验收也无法单独解锁 task02。这是持久依赖图的问题，不是 DSH 模型 busy。

新增 `conductor_dependencies_update`，在事务内以 expected_blockers 检查当前完整前置集合，显式替换硬边并保留软边。仅从未派发且未占位的 pending/ready 下游允许调整；检查相关所有权、原执行排空/审批、无环及配置，并追加主控/时间/原因/前后集合审计。取消记录、旧尝试、已改源码和预算保持原状；替代任务仍须 accepted 才能解锁下游，接口不自动派发。

### 原游戏主控重载 MCP 后可提交的请求

工具：`conductor_dependencies_update`。由真实原父聊天 `01a163a7-5baf-7b00-a9cc-0ab86a518554` 在已绑定游戏项目的连接中提交；先重新读取 graph 核对集合。如现场已改变，调整 expected_blockers 并使用新 request_id。

```json
{
  "request_id": "ik-p1-replace-obsolete-queue-edge-20261024",
  "task_id": "ik-p1-fix02-snapshot",
  "expected_blockers": [
    "ik-p1-fix01-queue-lifecycle",
    "ik-p1-queue-lifecycle-session99"
  ],
  "blockers": ["ik-p1-queue-lifecycle-session99"],
  "reason": "用户确认旧任务已作废，撤销旧取消任务的依赖，保留 session99 替代任务的验收门禁"
}
```

本桥接修复聊天仅只读核对游戏账本，未冒用原主控身份提交上述操作，未变更游戏边或预算，也未创建/派发游戏任务。实际新任务由原聊天继续运行，其进度不属于本次桥接测试结论。全局 MCP 新进程已验证发现 27 项工具；父子技能安装副本更新为合同修订 5。测试、安装与只读现场证据集中在 `.run-data/tests/0.2.0/dependency-installed/`，最终回归结论见 TESTING.md。

## 16. 2026-10-24 原主控真实重连、自重启、依赖替换与再次派发

开发聊天正式交回原主控后，原主控从自身环境取得 CODEX_THREAD_ID=01a163a7-5baf-7b00-a9cc-0ab86a518554，使用当前 MCP 正式 connect 绑定同一 Unity 项目及原 brain_id=4e9177da41401085，没有另起同身份 stdio 进程。

- conductor_restart(request_id=ik-parent-restart-supervisor-contract6-20261024-1) 成功：supervisor_pid=46664，previous_worker_pid=47828，worker_pid=10472，restart_count=1，binding_preserved=true，restart_error=null。describe.runtime 与回执一致；runtime_tools 实际返回 30 项工具，技能合同修订 6。配置未漂移，路由仍为父会话 session-99d23124-6e6f-4a78-9849-da0f36f96525、agent2/ds-4.1-f、reasoning_effort=null、shared 单写入。
- 重新读取完整图后，conductor_dependencies_update(request_id=ik-p1-remove-obsolete-fix01-blocker-20261024) 成功，将 task02 的硬前置从 [ik-p1-fix01-queue-lifecycle, ik-p1-queue-lifecycle-session99] 改为 [ik-p1-queue-lifecycle-session99]。change_id=0f5e32a5bea04eacad134be42b8201ad；旧 cancelled 历史、尝试与预算均保留，未把替代任务当成 accepted。
- session99/a1 已原生 completed/drained，191 次工具调用、无待审批，但交付含 commands[].exit_code=null，被 schema 拒绝；任务 blocked/delivery_unparseable，delivery_get 返回 delivery_missing。未知退出码应省略，父侧未修改原 delivery 来伪装合法。原生结束与交付可读是两层状态。
- a1 自报未改三份白名单源码；原主控核验源码哈希与派发前一致。它还自报权限探针误清空 README 后从 Git blob/此前内容重建，无法与原始未提交字节逐位比对。不能把自报恢复当独立验证，后续任务明确禁止对白名单外文件做写入探针或重建。该问题说明异常恢复期间仍需审查 Agent 的实际操作边界。
- 主控独立源码审查发现 ReentrantExecutors.Calls 缺成员、多个重入测试设置与断言矛盾、executor 回调后沿用旧阶段边界，以及取消/失效后的实际 WorkUsed 未从阶段预算扣除等问题；具体实现任务写入游戏项目 docs/tasks/P1审查问题修复派发计划.md，未由主控擅自实现。
- 主控在默认权限下串行运行 Tools/Verify.ps1 -Task EditMode，入口退出1、Unity退出-536870911。新日志有 BuildReportRestService / Socket AcceptAsync 崩溃栈，XML仍是2026-10-22旧文件；不是本轮测试通过，也不能据此宣称上述编译问题已由Unity实测复现。没有修改ACL、提升原生权限或替换引擎。日志存游戏 a1 交付目录 parent-editmode.log、parent-unity-editmode.log。
- 对已排空但交付无效的 a1，正式 conductor_rework(request_id=ik-p1-session99-invalid-delivery-code-rework-20261024) 创建 ik-p1-queue-lifecycle-session99-a2；随后 conductor_dispatch(request_id=ik-p1-dispatch-session99-a2-after-reconnect-20261024) 成功返回 running。原生子会话=session-87d7497e-eb8d-4459-b8ef-f28ab83e8f3f，派发后原生日志已实际出现20条 tool/call，而非仅 delivered 回执。rework_count/limit=1/1，infra_retry_count/limit=0/2；未追加预算，未派发 task02。

本节是原主控本轮实际结果；a2 此时仍在执行，尚无可接受的交付。当前共享单写入、硬依赖链不存在安全并行项，后续须独立核验真实 delivery、差异和新鲜测试证据后才能推进。

### 16.1 a2 后续独立复验与原生长调用停滞（2026-10-24 11:33，Asia/Shanghai）

原主控继续跟踪同一 a2，原生工具调用已达62。该次 pwsh 的实际 timeoutMs=1800000，命令以 Start-Process -Wait -PassThru -NoNewWindow 启动精确 Unity 6000.6.7f1，将日志/XML写入其私有 TEMP 下 unity-a2-testrun（属于临时诊断，不能替代任务规定的统一入口）。临时 EditMode.log 在11:28:37后不再更新：明确出现 Package Manager 无法连接 Upm-26848 本地 IPC、准备返回码1；原生 tool/result 仍只有61条，任务仍running、无待审批。不能仅凭模型会话running判断Unity仍有效测试，也不能把此情况误报为模型忙或重试新attempt。可能涉及 Start-Process -Wait 的子进程树等待，需要在DSH原生调用/进程层检查；当前证据未证明具体哪个残留子进程。

在不启动第二个Unity、不修改源码的前提下，原主控将当前真实 FixedStepClock.cs、ScheduledTask.cs、SimulationTaskQueue.cs 在内存编译，执行两个最小行为复验：

- Movement预算2、单任务、每次Execute只用1、首步向Economy入队：实际 WorkUsed=1 / 原任务进度1 / Calls=1，预期继续推进至2。a2仍未在executor回调后刷新本地阶段边界，其新回归让执行器一次用完整share，漏掉该故障。
- 三个同级Movement任务、预算3、每次Execute用1、连续4Tick：实际进度4/0/8，Calls=12。NextRunnable从已推进anchor开始又按offered/index偏移，导致中间任务持续饥饿，违反有界公平。

复验记录：游戏 .conductor/artifacts/ik-p1-queue-lifecycle-session99-a2/parent-minimal-behavior.json，记录了实际源码SHA256。Queue哈希 ACA7C4053E185C9072418CE85D53268FCE1A5D4C5366122D69E762464C8CFBB3。不是Unity门禁或Player证据，没有创建永久测试runner。该版本存在可复现阻断，不能accepted；a2仍待原生长调用返回和合法交付，未进入正式review，未派发task02，也未取消/重派/增加质量或基础设施额度。

## 17. Cursor 主控与取消恢复入口（2026-10-24）

桥接仓库新增 Cursor 主控，不接管游戏父聊天 `01a163a7-5baf-7b00-a9cc-0ab86a518554`，也不改游戏账本、路由或 a2。

- 全局 `conductor_connect` 增加可选 `host`。省略时仍是 `codex`。Cursor 传 `host=cursor` 和当前 Cursor 聊天 ID。该 ID 与 DSH 父会话不是同一个身份。安装入口是 `scripts/install-cursor-mcp.py`，说明见 `docs/CURSOR_SETUP.md`。
- 本机继续复用已有 DSH 父会话 `session-99d23124-6e6f-4a78-9849-da0f36f96525`，provider `agent2`，model `ds-4.1-f`，不声明 reasoning effort。Cursor 主控不新开 DSH 父会话。
- 新增 `conductor_resume`。只接受任务状态 `cancelled`，且原生状态同为 `cancelled`、`drained=true`、无待审批、无待消费请求。保留旧 attempt 和 infra/rework 计数，不自动派发，不把取消记成零工具失败。`failed` 仍走 retry / failure_reassess。共享或单写入时，其他执行未结束返回 `resume_busy`。新尝试冻结恢复当时的 DSH 路由。
- 合同修订 7，工具目录 32 项。受影响套件 118 passed、1 skipped。当前 Cursor 聊天在重载 MCP 之前没有 `conductor_*`，因此本轮没有用 Cursor 身份连接游戏项目，也没有恢复或派发游戏任务。
- §16.1 的原生长调用停滞还没有单独的进程级恢复。a2 若仍在 running，不能用 resume 打断它。

## 18. 重启及近期修复的独立复查（2026-10-24）

本节保留审查时的故障现场；后续修复与验证见第19节。

用户要求检查 Cursor 增加重启按钮及部分修复后的剩余问题。本轮审查当前工作区（HEAD a8cbf15 加全部未提交改动）；现有改动尚未分提交，不能将每项改动或缺陷单独归因于 Cursor。本轮只补审查记录，不修改业务代码、不重载用户 MCP、不派发 DSH，也不改游戏账本。

### 已独立复现的缺陷

1. **P1：异常退出留下的发现文件会阻止后端重新启动。** `conductor/panel.py:160` 对 `.conductor/approval-bridge.json` 直接使用独占创建，启动前没有核验并恢复已失效的实例。在隔离项目放置 pid=0、离线端口的发现文件后，真实 `python -m conductor.panel --desktop` 退出 1，抛出 FileExistsError，原文件不变。Rust 重启入口继续调用同一启动逻辑，因此按钮不能自行恢复这种现场。修复应核验真实实例/命令行/端口后，对明确失效的文件保留备份并有互斥地恢复；仍存活或无法确认的实例不得接管。验收同时覆盖死实例恢复、活实例拒绝、并发启动、启动失败后的再次重试。
2. **P2：双宿主配置重载可能只成功一半。** `conductor/mcp_reload.py:158-160` 先落盘 Cursor，再处理 Codex，最后才写项目重启信号。隔离复现中 Cursor 配置合法、Codex TOML 损坏；接口返回 mcp_reload_failed，但 Cursor 的代次已经变化，项目既无成功回执也无重启信号。可能让 Cursor 自行重连，而界面只显示失败。应先读取、解析和生成全部候选配置再提交；提交阶段也需处理并发改动和部分写入失败，提供准确的部分结果或安全恢复，不能覆盖其他程序的新配置。验收需覆盖第二宿主解析失败及落盘失败，不能只覆盖第一个宿主损坏。
3. **P2：重启接口只对最近一次请求幂等。** `conductor/mcp_reload.py:153-156` 与 `conductor/runtime.py:38-42` 仅保存最后一份回执。隔离调用 A、B、再次 A 时，A 的 MCP 代次及项目重启代次均再次变化，与“相同请求只执行一次”的约定不符；网络重试与另一点击交错时会多重载一次。应持久化按 request_id 查询的有界回执，或明确拒绝过期请求，并覆盖交错重放、进程重启及并发请求；不能只测紧邻的 A、A。

复现结果和真实后端错误日志：`.run-data/tests/0.2.0/cursor-review-current/manual-5sakqzbo/review-reproductions.json`、同目录 `stale-backend.stderr.log`。这些均为隔离夹具，不含用户真实 MCP 凭据；没有保留独立的临时测试 runner。将来修复时应把上述行为覆盖归入已有 test_panel / test_mcp_stdio 套件。

### 仍然存在的观测缺口

静态核对 `plugins/conductor-dsh/src/index.js:128-144,163-174,201-211`：尝试状态在开始及审批事件时发布，native_tool_calls / effective_options 等统计到 finally 才写出；循环中的 presence 心跳没有提供当前工具、最后结果时间或已运行时长。§16.1 的长调用观察问题因此仍未收口。需要发布脱敏的原生工具进度，并区分插件在线、工具执行中和工具超时；不能因时间长就判模型 busy、释放写入槽或自动重派。本轮没有为验证此项调用真实模型。

### 本轮验证边界

完整现有 pytest：155 passed、1 skipped、3 failed，耗时 139.33 秒；三个失败全部是 test_panel 中 HTTP 客户端遇到沙箱 WinError 10013。随后仅将已有面板套件放到允许 loopback 的上下文复验：8 passed，耗时 4.09 秒。未重复全量套件；上述三个新复现不在原有通过覆盖内。原生窗口、宿主实际重连和真实 DSH 任务尚未由本轮重新验收。具体入口与输出见 TESTING.md。

## 19. 第18节逐项修复（2026-10-24）

用户要求逐项修复，并明确减少非必要防御性代码。本轮复用现有账本事务、请求幂等表、插件轮询和测试入口，没有增加恢复框架、数据库表、依赖或自动重试策略。

1. **失效发现文件阻止启动：已修复。** 启动在现有账本事务内串行检查发现文件。旧 PID 已退出时保留一份 `approval-bridge.stale.json` 并创建新实例；旧 PID 存活或无法确认退出则拒绝接管，不结束其他进程。现有 test_panel 增加真实后端进程回归：拒绝第二实例、强制结束本测试自己的后端、遗留发现文件后重新启动、正常退出清理均通过。
2. **双宿主配置只成功一半：已修复。** Cursor/Codex 的解析和候选内容生成均在写入前完成；提交失败时恢复本次已写入且未被其他程序再次修改的配置。未能恢复会明确返回文件名，不掩盖部分失败。原 test_panel 补第二宿主解析失败和写入失败两个场景，均验证两份配置字节不变且未发出项目重启信号。这里不承诺两个宿主无法观察写入的先后次序。
3. **交错请求重复重启：已修复。** 项目重启和 MCP 重载均复用已有 IdempotencyStore/brain_requests 保存请求回执；A/B/A 返回 A 的原回执，但保留 B 的当前代次，不再次写配置或触发重启。没有建立另一份历史缓存或清理体系。并发同请求仍沿用既有规则：进行中的跨连接请求可能返回 effect_unknown，明确不重复执行；完成后可重放原结果。
4. **长调用实时观察：已修复。** 插件复用500毫秒轮询，每两秒发布 native_tool_calls、native_tool_results、native_progress，包含最后事件时间、待返回工具数、当前最早待返回工具名称/时长/原生声明超时。用真实工具事件结构按 callId/toolCallId 配对；不复制命令、参数或结果正文。超过工具声明时限只标记 overdue，不判断模型 busy、不取消、不释放写槽、不重派。Python adapter 将这些信息传入原 status/wait 和桌面任务原始记录。模拟宿主已验证持续工作、审批等待、返回结果后清除当前工具、终态不会被后续心跳覆盖。

部署时另外发现旧版插件两份目录都没有可选 approval-client.mjs，导致升级器预检报 ENOENT。已让原升级入口支持该旧版情况并补齐文件，复用原 Node 离线安装回归；没有扩展到任意缺失文件或忽略版本漂移。两个实际项目确认无未排空执行后，已备份升级并仅重载自有 activation，恢复配置原文；两项目的新 presence 都报告 `95b7a36c3a66e8462e688cdc9f3a62459e5586699c021c0a1543a1db4ac79d97`。备份位于实际 profile `.plugin-manager/conductor-backups/2026-10-24T10-28-35.724Z`，安装证据在 `.run-data/tests/0.2.0/restart-repair-installed/plugin-reload.json`。

验证：现有核心全量163 passed、1 skipped（119.85秒）；后续安装器旧版兼容收口由原 Node 生命周期入口复验1 passed（14.79秒）。原生桌面现有 --smoke-reload 在隔离项目及临时 Cursor/Codex 配置中退出0，后端PID由32596变为22912，窗口实际加载7项夹具任务。截图/回执在 `.run-data/ui/0.2.0/restart-repair/`；没有重新编译未改动的 Rust/Qt。当前 MCP 工作进程也已正式重启。未修改游戏业务源码、派发模型、批准原生权限或把宿主配置更新声明为真实模型验收；真实执行中的进度展示仍需后续任务实测。测试入口和覆盖维护见 TESTING.md。

## 20. 继续检查恢复机制并恢复游戏执行（2026-10-24）

用户要求继续发现并修复其他异常，收口后再指挥 DSH 开始游戏项目。本轮重点检查审查失效、整改事务、取消/排空、未知派发和插件中断；未将检查扩展成新容错框架。以下均保留原契约和历史记录。

### 新复现并修复的四组问题

1. **源码变化后审查无法重新开始。** 原 review_submit 返回 source_changed，但任务仍 in_review，review_start 又只允许 completed。现将该次审查保留为 stale，任务回到 completed，父 Agent 使用新 request_id 重新审查；不消耗执行整改预算、不创建新尝试、不自动接受。验证命令改变源码时也走同一路径。
2. **failed 任务的质量整改没有核验排空。** 原实现仅对 blocked 检查原生结束；构造 failed 任务及未排空、待审批、尚有待消费请求，均能错误创建新尝试。现在所有质量整改都核验原执行；不满足时返回 rework_not_drained，原记录和预算不动。上游失败仍使用独立 retry 流程，不改分类或放宽审批。
3. **整改写入中断留下半条尝试。** 原实现分次提交旧尝试、新尝试、任务状态和预算。SQL 注入写入失败时复现出孤立的新尝试。现在复用既有 BEGIN IMMEDIATE 事务一次提交，并在事务内复查当前尝试、所有权和额度；失败完整回滚。两个连接同时整改也仅生成一个新尝试、计费一次，无新增表或回滚框架。
4. **派发前取消记录不完整。** 原生队列尚未创建 Agent 就取消时，报告缺少明确的空审批列表与零工具计数，部分恢复检查无法确认无执行。插件已补齐这些事实字段。父侧已有 queued 整改尝试但尚未 dispatch 的取消也曾无法 resume；现在在原事务内记录 cancelled/not_delivered，按父侧派发前取消证据恢复，无需等待从未存在的原生会话。取消按事务内最新状态决定 cancelled 或 cancelling，已派发执行仍须跟踪排空；不回退两类预算、不自行重派。

既有 test_fsm_integration_mock、test_idempotency、test_adapters 及其 Node 生命周期入口已覆盖以上行为。先复现失败后修正：前三组对应5项原回归失败；派发前恢复另有1项失败；Node 取消用例确认 undefined 审批列表缺失。受影响最终83 passed、1 skipped；最终全量169 passed、1 skipped（122.96秒）。具体入口见 TESTING.md。新版插件在两个实际项目均报告 `cf575aa0f504ccc5590895fa749c6d499f6e70d5632c16b3e936bc092d04e213`，备份 `.plugin-manager/conductor-backups/2026-10-24T10-51-00.522Z`。MCP worker 58620→55976，binding_preserved=true；未重启 Codex 或整个 DSH。

### 实际恢复游戏执行

- 正式 read_thread 核对原游戏聊天已停止推进并完成交接 h-24bd0bccd623；当前真实聊天 ID 01a163bd-e4ae-78f3-aeec-0a71e1a33e34，brain_id=367f4a1e9cc45323。直接使用已绑定官方 MCP，没有另开同身份连接绕过守卫。
- 保留旧 cancelled 任务和 a2 无效交付，复用 session99 替代任务。按用户此前明确的“在此过程中你有无限重试权利，对应的是每次出现问题你都要整理成文档并且着手修复”，正式追加一批5次质量整改额度；authorization_id=f95481fcfd7b47aeb3de3fdf14e36fd9，额度1/1→1/6。正式 rework 创建 `ik-p1-queue-lifecycle-session99-a3`，质量次数变为2/6，基础设施仍0/2，没有重置计数或换 task_id。
- 原任务计划顶部补充当前两处已独立复现的代码缺陷、明确原三文件白名单和交付预检；父侧源码及 README/Verify 基线保存在游戏 `.conductor/artifacts/parent-baseline/`。本次不让 DSH 再启动 Unity；代码执行结束后由父侧统一入口串行独立验证，不改变原验收标准。没有修改游戏业务源码或验证脚本。
- 正式 dispatch 已返回 running，工作区为原游戏根目录，原生会话 `session-902dd382-839a-4590-a4d0-8bc182edbb29`。真实观察已出现27次工具调用、26次返回，当前工具/耗时/超时标志正常进入 status/wait；effective_options 为 agent2 / ds-4.1-f / reasoning_effort=null，无待审批。这是新增进度的真实 Harness 证据，尚非代码验收通过。
- 证据：`.run-data/tests/0.2.0/recovery-installed/{plugin-reload.json,game-live.json}`。02—07仍待上游 accepted，未越过依赖。README 和 Tools/Verify.ps1 对父侧基线字节未变。
- 后续已确认三份允许源码实际修改，实时调用与返回持续增长，无待审批或桥接阻塞。子 Agent 额外创建临时 harness 并尝试不同编译器/运行时，偏离本次“不新增 runner”的指示；此项作为执行偏差记录，父侧不采用含 stub 的临时测试结果作验收证据，仍以真实源码、统一 Unity 门禁和独立复验为准。当前继续跟踪原a3，未因等待超时创建新尝试或派发02；最新观察保存在 game-live.json 的 latest_observation。

## 21. 暂不运行Unity，桥接基础框架构建与真实闭环（2026-10-24）

用户将本阶段收敛为桥接基础框架构建与验证，明确不运行Unity。游戏P1仍停在验收门禁前；本节的成功只证明桥接流程，不证明游戏代码或Player通过。

### 本轮发现和修复

- **429明确恢复时间被缩短为30秒。** 游戏session99/a3最终因供应商429结束，原生已failed/drained，171次工具调用全部返回。原错误明确 `reset_at=1792853776000`，即Asia/Shanghai的2026-10-24 22:56:16，旧实现仍写retry_after=30。分类修订2026-10-24.2支持Unix秒/毫秒的绝对reset_at；Python读取旧失败、原生插件重新启动恢复冷却时均遵守该期限，不重写旧state/error或自动重派。冷却仍按provider/model区分。
- **模型未配置被算作executor失败。** 将原生“has no configured model”精确识别为configuration。旧executor记录只有在现有原生证据确认failed、drained、零工具调用、无审批及无待消费请求时，才允许通过正式infra retry继续；保留原分类与错误，仍计基础设施预算，质量整改入口拒绝这类错误。复用已有核验证据方法，没有增加恢复协议或数据库表。
- **明确换模型后仍被旧模型冷却阻塞。** 原retry无条件等待旧attempt的retry_at。现只在原执行已排空、用户已明确配置另一个已知provider/model时允许按新路由准备重试；同一路由继续遵守原截止时间。旧失败和预算历史不变，不自动选择备用模型；新路由的独立冷却仍在派发前检查。原回归先复现retry_backoff，再以同模型阻挡/新模型可准备的双向断言验证修复。
- **Windows短暂占用原子状态文件导致启动失败。** 最终全量出现一次presence.json替换EPERM。将处理限定在Windows原子rename的EPERM/EBUSY：最多再试两次，等待25/50毫秒；持续失败照常返回，不删除旧文件、不修改权限、不重放Agent任务。原Node生命周期测试注入两次占用，验证新实例能启动且原任务不重复执行。
- 配置失败时额外读取原生只读模型目录，只报告id/name，便于区分显示名称与请求ID；不输出凭据，不增加轮询服务或修改供应商设置。

### SG配置和真实桥接验收

用户授权备用模型deepseek-v4.1-flash-sg。初始三次桥接小任务尝试均被原生拒绝为未配置，零工具调用；第三次记录的原生agent2模型表确实没有SG，保留失败现场，没有猜用不带SG的模型。随后用户选择保留SG并刷新配置，又将显示名称改为Deepseek-V4.1-Flashsg；确认当前profile已保存模型id=deepseek-v4.1-flash-sg、name=Deepseek-V4.1-Flashsg。原生供应商配置生效后，保持原id继续同一个桥接任务。

独立桥接验证需求bridge-foundation-validation，与游戏P1没有依赖边：

- 任务 `bridge-foundation-live-20261024`，实际成功尝试a4，原生会话 `session-0aef5474-338e-4bef-a4e1-f401c70afe4b`；agent2/deepseek-v4.1-flash-sg，不声明effort。9次原生工具调用/返回，0个工具错误，无待审批。
- 实际写入本次目录proof.txt，精确UTF-8无BOM、55字节、单LF；SHA256=`5cdf8021b32d5eaad57ef0b853768beb8d0519a005d9e59f282182da085c1f77`。原生pwsh实际读取SHA256成功，canonical schema预检成功，最终交付可读。
- 父侧在review_start前后独立复验字节、nonce、schema、原生日志和7份受保护文件哈希。三份游戏源码、README、Tools/Verify.ps1及原游戏a3的state/error均未被桥接小任务改变。
- review_id=`bridge-foundation-live-20261024-r6d52cc1f`；正式review_submit已accepted，ready=[]；独立桥接需求已done，游戏02—07没有解锁。基础设施次数3/3，质量整改0；追加的一次infra额度按用户原有明确的无限重试授权审计，没有重置旧计数。
- 父侧证据：游戏 `.conductor/artifacts/bridge-foundation-live-20261024-a4/parent-review.log`；桥接安装与独立核验：`.run-data/tests/0.2.0/foundation-installed/`。真实任务证明当前正常沙箱下的文件写入、pwsh读取、交付、主控审查闭环；本轮没有触发真实提权审批，审批仍以既有夹具覆盖为边界。

### 构建产物与验证边界

Python wheel和DSH插件tgz已离线重打包，核对wheel内42份源码/资源与当前源码一致、32项MCP工具；从wheel隔离启动实际MCP并完成模拟派发、交付、验收及重启保留绑定/状态。Rust/Qt Release增量构建和部署成功；现有原生GUI --smoke-restart/--smoke-reload在临时项目与宿主配置中退出0，任务/选择保留，后端PID实际更换。未改真实Codex/Cursor配置来做该GUI测试，也未启动Unity。

最终产物及SHA256集中在 `.run-data/packages/package-verification.json`；测试命令与实际结果见TESTING.md。先前18工具版本的包记录已由本次实际构建与验证替换，未发布、提交或推送。
