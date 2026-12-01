# Conductor 父子 Agent 通信标准

适用运行时：Conductor 0.2.0；skill 合同修订：7。此文件在 Agent Bridge 源码仓库维护；仅维护仓库时使用 `scripts/sync-agent-skills.py` 同步到两个 skill。安装后的 skill 不需要运行这个脚本。随 skill 提供的 task-envelope.schema.json / delivery.schema.json 从运行时 schema 导出，不另创线协议。

以下 JSON 是**模板数据**，不是应立即执行的操作。替换示例任务、路径、路由和实际命令结果后使用。相同 request_id 只重放完全相同的请求；新操作使用新 ID。父 Agent 在 plan_apply 中指定稳定 task_id；attempt_id 由网关生成，父子双方读取实际返回值，不自增猜测。审批 ID 与指纹使用原生/桥接实际返回值，Agent 不编造。

## 1. 传输与相关标识

| 层 | 载体 | 负责写入的一方 |
|---|---|---|
| 计划、派发、等待、验收、整改 | 当前 Harness 的 Conductor MCP 工具参数 JSON | 父 Agent |
| 本次执行任务 | 网关生成 TaskEnvelope，再渲染为 `# Conductor Task` 提示 | 桥接；子 Agent 读取 |
| 执行目录、原生父会话和模型 | DSH 插件内部请求与原生执行环境 | 桥接/插件；Agent 不手写 mailbox |
| 最终交付（包含未完成报告） | 本次 delivery_path 的 UTF-8 JSON 文件 | 子 Agent |
| 执行状态、取消与审批状态 | 原生会话事件、桥接 ledger 和 MCP 查询 | 桥接/插件 |

`task_id` 是稳定任务；`attempt_id` 是本次执行，整改会换 attempt；`request_id` 是一次父控操作的幂等键。`dispatch_ref` 是传输回执，`native_session_id` 是实际子会话，均不能替代 task/attempt。父聊天路由由已注册主控及任务所有权确定，不接受子 Agent 自报新的接收人。

TaskEnvelope **没有 cwd 字段**。子 Agent 使用桥接启动的真实 cwd；父 Agent 使用 dispatch 返回的 workspace，以及 status / delivery_get 的当前尝试信息。所有报告 JSON 禁止未知顶层字段；需要说明阻碍时放进既有 summary 和 checklist，不给当前协议增加 `status/type/message_id/version`。

## 2. 父 Agent 提交计划

全局 MCP 首次使用先绑定当前项目及真实父聊天。绑定只生效于本 MCP 进程，之后不能换项目、host 或身份；不绑定就不能读写项目。Codex 省略 host，session_id 从当前环境 CODEX_THREAD_ID 获取。Cursor 主控传 host=cursor，session_id 从当前环境 CURSOR_CONVERSATION_ID 读取，不能把 DSH 父会话 ID 填到这里。固定项目模式仍可空参数 connect。DSH 路由使用另一组原生会话 ID，不能把两个 session_id 混用。用户指定复用已有 DSH 父会话时，不要新开一个。

<!-- contract: conductor_connect -->
```json
{"project_path": "E:\\path\\to\\project", "session_id": "actual-parent-chat-id", "host": "cursor"}
```

项目没有 DSH 路由时，按用户选择保存一次；不会发送模型请求，也不覆盖其他项目。DSH 插件需启用 autoDiscover，并在 Desktop 打开该项目。

<!-- contract: conductor_dsh_configure -->
```json
{"session_id": "session-native-dsh-parent", "provider": "chosen-provider", "model": "chosen-model"}
```

`conductor_dsh_configure` 可选 reasoning_effort：省略表示保留当前配置；显式 null 表示不向原生请求声明 effort，与 off/high 不等价。旧 dsh-options.json 只在正式 TOML 没有该选项时兼容读取；新请求把选项冻结到 mailbox 和 attempt.runtime.execution_options，原生实际请求头另存 effective_options。旧 attempt 的 prompt/模型选择不会被新配置改写。

配置外部修改后，describe.configuration 给出 disk_revision、effective_revision 和 stale。Codex 模型、Provider、推理强度、执行模式和沙箱支持热切换。桌面和 MCP 可在任务运行、中断或派发结果未知时保存。已派发的尝试沿用原路由，后续派发自动加载新默认值，也可用 conductor_config_reload 立即刷新。涉及其他执行策略时，仍需在项目空闲后重载。

MCP 绑定项目后和桌面服务运行期间，后台每 10 秒主动观察主控会话与活动尝试。用 conductor_agent_probe 查看采样时间、过期标记及每个尝试的证据。Codex、DSH 和 Antigravity 可读取原生会话状态，Cursor 可观察指定会话记录的写入时间。其他主控可观察 MCP 进程，缺少原生轮次证据时执行状态为 unknown。Codex、Cursor、Antigravity 本机 CLI 尝试核对系统进程及日志进展，120 秒无输出或重复输出供排查。连续两次确认进程退出而执行文件仍报运行时，桌面服务或有写权限的原主控可记录执行器缺少退出回执，并保留原有交付文件。探针不会自动重派。

Windows 上，绑定项目的 Agent 调用 MCP 时自动打开该项目的桌面工作台，重复调用复用已打开的窗口。无界面环境可设置 CONDUCTOR_DESKTOP_AUTOSTART=0。用户可在工作台所选任务的标题旁点击「停止任务」。Codex、Cursor、Antigravity 的新建本地 CLI 尝试会中断各自的进程树。DSH 通过原生取消请求收尾，桌面邮箱执行端应检查 conductor_worker_inbox 返回的 cancel_requested，收到本尝试的停止信号后中断工作，并用 conductor_worker_complete(status="cancelled") 确认。

<!-- contract: conductor_configure -->
```json
{"workspace_mode":"shared", "single_active_worker":true, "max_active_workers":1, "infra_retry_limit":2}
```

有未提交/未跟踪源码时，HEAD worktree 会在准备 attempt 前拒绝；明确选择 shared 串行，或由用户准备适用基线，不静默提交、stash 或复制文件。infra_retry_limit 只影响之后新建的任务，不能覆盖既有任务预算。

已失败的基础设施尝试在 drained=true、退避时间已到且预算足够时，用独立入口准备重试；返回 ready 后仍需 dispatch。503/qoder_model_busy 与嵌套 403 同时存在时保留原始错误，按外层繁忙和结构化信息处理，不直接判登录失效。父聊天 wait 超时不属于模型失败。插件按精确 provider/model 退避，失败排空后释放原生槽；不自动重派或更换模型。

<!-- contract: conductor_retry -->
```json
{"request_id":"demo-infra-retry-1", "task_id":"task-a", "expected_attempt_id":"task-a-a1"}
```

基础设施重试和代码质量整改分账；旧任务迁移时基础设施额度为 0，历史 rework_count 不回退。以下仅是用户已明确追加一次后的调用格式，**示例文字不构成授权**。不能从普通实施授权推断追加预算。

明确的上游请求拒绝（403、invalid_request_error、request illegal、upstream_code=11140 同时出现）分类为 upstream_request_rejected，不属于自动放行的 INFRA_FAILURES；普通 403 为 upstream_denied，不推断为凭据失效。历史 state 的 executor 分类保留，details 分别返回 stored_failure_class、recomputed_failure_class 和分类版本，不能用修订后的正则直接覆盖原始证据。

恢复当前已失败、明确排空、零工具调用且无审批的原生尝试前，调用以下重评估接口并说明原因。服务端将 source_sha256、classifier_revision、configuration_revision、原/新分类和主控身份写入 append-only failure_assessments。重评估不创建新 attempt，不派发、不增加或消耗预算；recovery_allowed=true 后才能按现有额度调用 retry。配置、证据或规则变化后旧评估失效，需要新 request_id 重评估；原始状态和错误日志不改写。

<!-- contract: conductor_failure_reassess -->
```json
{"request_id":"demo-failure-assessment", "task_id":"task-a", "expected_attempt_id":"task-a-a3", "reason":"核对当前原生请求拒绝、排空和工具调用证据，为用户选定路由准备有界恢复"}
```

错误码分别为 retry_not_drained、retry_reassessment_required、retry_assessment_stale、retry_failure_class。任务状态是 cancelled 时 retry 返回 retry_state，不能把取消当成 failed。有剩余额度时不追加预算；之前已被幂等保存为错误的 request_id 不复用于新恢复操作。

已取消且原生状态为 cancelled、drained=true、无待审批、无待消费请求时，用 conductor_resume 准备下一次 ready。它不消耗基础设施或质量整改次数，不改写旧 attempt/state，不自动派发。user_reply 必须是用户明确同意继续该任务的原文。新尝试冻结恢复当时的 DSH 父会话、provider、model 和 reasoning_effort；之后派发仍用这份冻结路由。未派发就被取消、因而没有 attempt 的任务可以不传 expected_attempt_id。共享工作区或单写入时，其他任务仍在执行则返回 resume_busy。

<!-- contract: conductor_resume -->
```json
{"request_id":"demo-resume-cancelled","task_id":"task-a","expected_attempt_id":"task-a-a1","reason":"原尝试已取消并排空，按用户授权继续同一任务","user_reply":"替换为用户明确同意继续该任务的原文"}
```

<!-- contract: conductor_retry_authorize -->
```json
{"request_id":"demo-explicit-infra-grant", "task_id":"task-a", "additional_attempts":1, "user_reply":"替换为用户明确追加本任务一次基础设施重试的原文"}
```

失败报告包含 failure_class、retry_after、retry_at、drained、last_heartbeat、native_tool_calls、native_retries、error_path 和 plugin_revision。原生次数无法可靠确认时用 null。完整错误存于 attempt 对应 .error.log，摘要不代替原始证据。插件实际 revision 由自身源码 SHA-256 生成并随 presence/state 返回；只看磁盘文件覆盖不能证明已热加载。

工具：`conductor_plan_apply`。例中 B 只有在 A accepted 后才能派发。description 附带子 Agent 执行引导；实际使用时加入父 skill 中完整引导或让执行端加载 worker skill。

<!-- contract: conductor_plan_apply -->
```json
{
  "request_id": "demo-plan-r1",
  "plan_revision": "demo-r1",
  "requirements": [
    {"requirement_id": "req-demo", "title": "依赖文档交付", "description": "先生成 alpha 文档，再读取并验证", "priority": "p1", "status": "active"}
  ],
  "tasks": [
    {
      "task_id": "task-a",
      "title": "生成上游文档",
      "description": "在 docs/result-a.txt 写入 alpha 和一个 LF 换行。作为 conductor-worker 执行当前任务，不接管主控，不自行派发/验收；全部操作结束后将真实 JSON 写入本次 delivery_path，遵守下方 report_format。",
      "scope": "仅 docs/result-a.txt；允许写本次 .conductor/artifacts 下的交付与日志",
      "out_of_scope": "其他源码、配置、主目录集成和外部发布",
      "acceptance_criteria": ["docs/result-a.txt 的 UTF-8 字节为 alpha 加一个 LF 换行"],
      "requirement_ids": ["req-demo"],
      "executor": "dsh:desktop",
      "reviewer": "codex:default"
    },
    {
      "task_id": "task-b",
      "title": "读取上游并生成验证文档",
      "description": "读取已验收的 docs/result-a.txt，在 docs/result-b.txt 写入 alpha: verified 和一个 LF 换行。作为 conductor-worker 执行当前任务，不接管主控，不自行派发/验收；全部操作结束后将真实 JSON 写入本次 delivery_path，遵守下方 report_format。",
      "scope": "只读 docs/result-a.txt；仅修改 docs/result-b.txt；允许写本次交付和日志",
      "out_of_scope": "改写上游文档、其他源码、配置和外部发布",
      "acceptance_criteria": ["上游文件字节未修改", "docs/result-b.txt 的 UTF-8 字节为 alpha: verified 加一个 LF 换行"],
      "requirement_ids": ["req-demo"],
      "executor": "dsh:desktop",
      "reviewer": "codex:default"
    }
  ],
  "edges": [{"from_task": "task-a", "to_task": "task-b", "edge_type": "blocks"}]
}
```

executor / reviewer 必须来自当前 describe，且验收与执行 Harness 不同。route 示例不包含原生 session/provider/model，实际沿用项目已绑定值。

### 已作废任务的依赖替换与撤销

plan_apply 是增量写入，省略 edges 不代表删除旧边。取消任务只终止该任务，仍不能视为交付已验收；旧硬依赖会继续阻塞。用户明确决定旧任务已作废后，父 Agent 先读取 graph，再用 `conductor_dependencies_update` 调整每个受影响下游；不重建同义任务绕过旧预算，也不直接改 SQLite。

<!-- contract: conductor_dependencies_update -->
```json
{
  "request_id": "demo-replace-obsolete-dependency-1",
  "task_id": "task-b",
  "expected_blockers": ["task-a"],
  "blockers": ["replacement-task"],
  "reason": "用户确认旧 task-a 已作废，改由 replacement-task 提供前置交付"
}
```

expected_blockers 必须是该下游当前**全部硬前置** ID；blockers 是替换后完整集合，保留仍需要的其他前置。明确不再需要任何前置时，blockers 为 []。替代任务需已存在且 scope/验收标准经正常计划流程定义。软边不变；替代任务只有 accepted 后才能解锁下游。

仅从未有过 attempt、未占位的 pending/ready 下游允许调整，验证下游及全部相关前置的所有权/交接、无环和当前配置。移除的前置有活跃/未知执行、取消未完成或未排空/待审批时拒绝。旧 cancelled 记录、原生修改、尝试、额度及审批历史不变；写入带主控、时间、原因及前后集合的审计，重算就绪但不自动派发。此接口用于作废依赖，不恢复原 cancelled task_id。

dependency_conflict 表示依赖在读取后已变化，重新读取 graph 并为新操作使用新 request_id；dependency_frozen 表示下游已执行或占位，不能调整；dependency_source_busy 需先跟踪原执行排空；dependency_cancelled 表示不能将已取消/取消中任务新增为前置。cycle_detected 拒绝环并回滚整次修改。旧 cancelled 前置仍保留在 blockers 时会继续阻塞，不能依靠取消自动放行。

## 3. 派发、跟踪与恢复

### Conductor 自重启与运行时工具目录

桌面“连接与设置 → 重启 Conductor 服务”重新连接桌面后端，并通知当前项目中已接入 supervisor 的 MCP 连接在当前调用完成后更换工作进程。父聊天也可仅重启自己连接的工作进程，stdio 连接和不可变项目/身份/访问权限保持不变：

<!-- contract: conductor_restart -->
```json
{"request_id": "demo-restart-conductor-1"}
```

相同成功 request_id 重放原回执；再次重启用新 ID。返回 supervisor_pid / worker_pid / previous_worker_pid / restart_count 等供核验。describe.runtime 显示当前工作进程、已加载的项目重启 generation 和最近错误。原生 DSH/Herdr 任务、审批和占位保留，不取消、不重派、不追加额度。当前工具调用串行结束后才重启；未知操作不自动重放。配置有漂移时仍须经过原安全 config_reload 守卫，不能用重启绕过活动/审批中的改配限制。启动失败保留原绑定和外部连接，修正原因后用新 ID 重试。

宿主可能缓存工具目录。新版连接一次性提供下列固定入口，之后无需通过重载 Codex 来发现新增业务工具：

<!-- contract: conductor_runtime_tools -->
```json
{}
```

<!-- contract: conductor_runtime_call -->
```json
{"name": "conductor_graph_get", "arguments": {}}
```

先用 runtime_tools 读取最新 name/inputSchema，再原样传递该业务工具参数；仍由新工作进程校验 schema、真实项目绑定、任务所有权、审批和幂等键，不能传递控制工具做递归调用。新业务工具的写操作仍需自己的 request_id。首次从没有 supervisor 的旧版 MCP 升级，需要将该旧连接重连一次；之后重启服务无需重启 Codex 应用。该功能不重载 DSH 原生插件或升级 supervisor 本身；只负责 Conductor 工作进程和桌面服务。

桌面窗口底部的「一键重启」会重启桌面服务，并把已注册的 Cursor `~/.cursor/mcp.json` 与 Codex `~/.codex/config.toml` 里 Conductor 条目的环境变量 `CONDUCTOR_MCP_RELOAD` 换成新代次。Cursor 监视该文件后会拆掉旧客户端并拉起新的 MCP 进程，从而加载新的 supervisor 和工具目录。Codex 在下次读取这份配置时使用新代次。相同请求只提交一次代次。其他 MCP 服务器的配置值保持不变。这一动作不重载 DSH 插件，也不改任务、审批或重试预算。设置页的「重启 Conductor 服务」仍只更换工作进程并保留当前 stdio 连接。

工具：`conductor_dispatch`。仅向 ready 任务调用一次；成功回执含 workspace 和本次 attempt_id，交付路径由网关生成，不由父 Agent 猜测。

<!-- contract: conductor_dispatch -->
```json
{"request_id": "demo-dispatch-task-a-1", "task_id": "task-a", "executor_override": "dsh:desktop"}
```

工具：`conductor_wait`。超时只代表本轮等待结束；不会取消，不会自动重发。相同 task_id 继续观察。

<!-- contract: conductor_wait -->
```json
{"task_ids": ["task-a"], "timeout_seconds": 30}
```

派发结果未知时先查询，需要恢复观察时使用 `conductor_reconcile`，不换 request_id 再发。

<!-- contract: conductor_reconcile -->
```json
{"task_id": "task-a"}
```

| 状态/返回 | 含义和下一步 |
|---|---|
| ready | 尚未派发，可按容量 dispatch |
| dispatched / running | 已交给执行器，继续跟踪原任务 |
| blocked / dispatch_unknown | 查询原尝试、原因与原生会话；未知或审批中不整改重派 |
| attention_required / approvals | 转交本次审批给用户，保持原生请求等待 |
| completed | 有合法交付可读，尚未通过验收，报告也可能明确未完成 |
| in_review | 父 Agent 已开始独立审查 |
| accepted | 验收通过，可解锁硬依赖；不代表合并/发布完成 |
| rework / failed | 查原因；确需整改且原执行结束后才能开启新 attempt |
| cancelling / cancelled | 取消请求仍在排空 / 已确认取消；不能把前者当后者 |

wait 最大 50 秒；当前聊天需继续调用才能持续观察，没有承诺能主动唤醒空闲父聊天。status 中的 executor mirror 和实际文件是证据来源，不向 mailbox 手写状态。

## 4. 子 Agent 接收 TaskEnvelope

这是桥接生成的内部对象形状。实际提示可为 Markdown，字段含义相同；读取收到的本次值，不照抄下面路径。

<!-- contract: TaskEnvelope -->
```json
{
  "task_id": "task-a",
  "attempt_id": "task-a-a1",
  "requirement_ids": ["req-demo"],
  "goal": "在 docs/result-a.txt 写入 alpha 和一个 LF 换行",
  "scope": "仅 docs/result-a.txt 和本次交付/日志",
  "out_of_scope": "其他源码、配置、主目录集成和外部发布",
  "acceptance_criteria": ["docs/result-a.txt 的 UTF-8 字节为 alpha 加一个 LF 换行"],
  "executor": "dsh:desktop",
  "report_format": "全部操作结束后将真实 UTF-8 JSON 写到 delivery_path，包含本次 task_id、attempt_id、summary、files、diff_stat、commands、checklist；未满足项标为 false。",
  "delivery_path": "C:/work/project/.conductor/worktrees/task-a-a1/.conductor/artifacts/task-a-a1/delivery.json"
}
```

delivery_path 在通用 schema 中可选，但当前文件交付桥接会提供它；缺失时请求父 Agent 修正，而不是自己选一个最终路径。没有子 skill 加载能力的 Harness 使用父任务附带的执行引导和网关 report_format，无需改原生插件或创建第二个主控。

## 5. 子 Agent 写 Delivery

最终文件是纯 JSON；没有外层 `delivery` 键，也没有文本块围栏。使用本次 ID，文件不超过 2 MiB；数字退出码、布尔 ok 不写成字符串。files 和相对日志路径均相对本次 cwd；父 Agent 校验日志时应解析成返回的 workspace 内完整路径。

<!-- contract: Delivery -->
```json
{
  "task_id": "task-a",
  "attempt_id": "task-a-a1",
  "summary": "已生成上游文档，并完成字节检查；等待父 Agent 独立验收。",
  "files": ["docs/result-a.txt"],
  "diff_stat": "1 file changed, 1 insertion(+)",
  "commands": [
    {"command": "python -c \"from pathlib import Path; assert Path('docs/result-a.txt').read_bytes() == b'alpha\\n'\"", "exit_code": 0, "output_path": ".conductor/artifacts/task-a-a1/worker-check.log"}
  ],
  "checklist": [{"item": "docs/result-a.txt 的 UTF-8 字节为 alpha 加一个 LF 换行", "ok": true}]
}
```

上面的退出码与日志是格式示例，只有确实执行并保存证据后才能填入。命令未执行或没有得到退出码时省略 exit_code，summary 写明原因；output_path 可以为 null。不要创建虚假成功日志来满足格式。

### 必须结束但未完成

不是等待原生审批的替代方式。仅在原任务确实不能继续、需要结束当前执行时写未完成交付；父 Agent 见 false 必须按未满足处理。运行时只验证报告结构，不自动以 checklist 决定验收。

<!-- contract: Delivery -->
```json
{
  "task_id": "task-a",
  "attempt_id": "task-a-a1",
  "summary": "未完成：任务所需输入不存在，已停止修改。请父 Agent 修正输入或给出后续安排；没有运行验证。",
  "files": [],
  "diff_stat": "0 files changed",
  "commands": [],
  "checklist": [{"item": "docs/result-a.txt 的 UTF-8 字节为 alpha 加一个 LF 换行", "ok": false}]
}
```

写最终文件前完成全部操作；优先同目录临时文件原子替换。写完后不继续改结果，再在原生聊天中简述交付位置。仅打印 `CONDUCTOR_DELIVERY ... END_CONDUCTOR_DELIVERY` 不等于当前桥接已收到报告。

## 6. 父 Agent 独立验收与整改

先 delivery_get 核对当前 attempt，再开始审查。

<!-- contract: conductor_delivery_get -->
```json
{"task_id": "task-a"}
```

<!-- contract: conductor_review_start -->
```json
{"request_id": "demo-review-task-a-1", "task_id": "task-a", "reviewer_ref": "codex:default"}
```

accept 必须是父 Agent 实际检查的证据文件，路径在项目/本次工作区内且存在、非空。单独的 note 或没有 path 的自报 command 不能作为通过证据。若使用 execute=true，完整命令还必须在 review_commands 白名单；通常父 Agent 自行执行只读检查并保存真实日志。

<!-- contract: conductor_review_submit -->
```json
{
  "request_id": "demo-accept-task-a-1",
  "task_id": "task-a",
  "decision": "accept",
  "evidence": [{"kind": "log", "path": "C:/work/project/.conductor/worktrees/task-a-a1/.conductor/artifacts/task-a-a1/parent-review.log", "note": "父 Agent 实际核验文件字节、差异及验收项的记录"}],
  "findings": []
}
```

<!-- contract: conductor_review_submit -->
```json
{
  "request_id": "demo-reject-task-a-1",
  "task_id": "task-a",
  "decision": "reject",
  "evidence": [],
  "findings": [{"severity": "major", "message": "交付声明未完成，验收项仍为 false；提供缺失输入后重做并提交实际验证结果。"}]
}
```

父 Agent 在 in_review 时提交 accept/reject。reject 至少一条 finding；major/blocker 未解决不能 accept。若验证改变源码或快照失效，重新开始审查，不删除审计绕过守卫。

<!-- contract: conductor_rework -->
```json
{"request_id": "demo-rework-task-a-1", "task_id": "task-a"}
```

rework 返回 ready 和新 attempt，**不会自动执行**；随后以新的操作 request_id 再 dispatch。新尝试使用其新 cwd / delivery_path。原执行仍活跃、等待审批或结果未知时不走该路径；不绕过 rework_limit。

## 7. 审批返回父聊天

父 Agent 用 `conductor_approval_inbox` 或 wait 返回的 approvals 获取服务器指纹，展示完整动作、原因与 cwd。子 Agent 保持原生等待；没有原生审批绑定时，不用这个 JSON 编造审批。

下面参数**仅在真实用户明确决定本次动作后**才能构造。outcome 允许 allowed-once 或 rejected；原文 user_reply 不由 Agent 代写。这里示例是字段模板，不代表本次用户已拒绝或允许任何动作。

<!-- contract: conductor_approval_decide -->
```json
{
  "approval_id": "approval-demo",
  "fingerprint": "SERVER_RETURNED_FINGERPRINT",
  "outcome": "rejected",
  "user_reply": "替换为用户针对本次完整动作的明确回复原文"
}
```

pending → decided 只表示决定已记录；resolved 表示插件提交匹配原生回执，仍须查看工具实际结果。不同动作、有效期或 attempt 不复用旧允许；不改 setPolicy、不关闭沙箱。
