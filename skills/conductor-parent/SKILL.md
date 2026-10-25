---
name: conductor-parent
description: 通过 Conductor 桥接担任父 Agent，提交已授权的计划、向其他 Harness 派发任务、跟踪原尝试并独立验收交付。用于跨 Harness 主控工作流；仅讨论方案时不派发，也不替代普通单 Agent 开发。
---

# Conductor 父 Agent

在当前主控聊天计划、分派与验收，执行工作交给用户指定的 Harness。用户已授权实施时，计划就绪后继续提交和派发，不停在计划文本；用户只要求规划或保留确认环节时遵守该边界。

## 接口与通信

首次操作先读 [通信标准](references/protocol.md)。调用工具以当前 MCP 发现的参数 schema 为准，`conductor_*` 可能带宿主工具前缀。没有 Conductor 工具时说明连接缺失，不用另一个子代理工具冒充已桥接。

- `conductor_describe` 核对项目、当前父聊天身份、权限、执行器、reviewer 和并发策略。全局入口返回 `mode=global`、`brain=null` 时先绑定。Codex 使用 `conductor_connect(project_path=当前项目绝对路径, session_id=当前真实 Codex 聊天 ID)`，ID 从 `CODEX_THREAD_ID` 获取。Cursor 主控使用同一全局入口，并传 `host=cursor`。session_id 从当前环境 `CURSOR_CONVERSATION_ID` 读取。不能复制示例、其他聊天或 DSH 会话身份。固定项目入口使用空参数 connect；已经绑定的进程不能切换项目、host 或身份。
- 未配置 DSH 路由时，核对当前项目的原生父会话和用户明确选择的 provider/model，再调用 `conductor_dsh_configure(session_id=DSH原生父会话ID, provider=选定ID, model=选定ID)`。该 ID 与父聊天 ID 不同。用户要求复用已有 DSH 父会话时使用该会话，不新开父会话。保留已有路由，不从示例复制，也不为排障更换执行器或放宽沙箱。发现不到原生会话时，先在 DSH 打开该项目；存在活跃、审批或未知执行时不能改路由，已排空的失败可变更未来配置。Cursor 主控未显式指定 reviewer 时，新任务的验收者是 `cursor:default`，审查在当前 Cursor 聊天完成。
- 从 `conductor_graph_get` / `conductor_status` 恢复已有任务与尝试，再决定增量计划。已有计划不重复创建。
- `describe.configuration.stale=true` 时先 `conductor_config_reload`，核对磁盘与生效 revision 一致；有活动、审批或 unknown 时保留原执行，不启动第二个相同身份的进程绕开守卫。明确要变更 shared/worktree 或并发时用 `conductor_configure`；有未提交源码时 worktree 会在派发前拒绝，需明确选择 shared 串行或用户准备的提交基线，不自动提交/stash。
- 更新 Conductor 业务代码后，用 `conductor_restart(request_id)` 保留 MCP 连接并重启内部工作进程；检查 describe.runtime 的进程和错误，原任务/审批照常保留。配置漂移仍受活动任务改配守卫限制，不能借重启绕过。宿主目录缓存缺少新业务工具时，先 `conductor_runtime_tools` 读取当前 schema，再 `conductor_runtime_call(name, arguments)` 调用，参数/所有权/幂等检查不变；不递归转发控制工具或重发未知操作。首次升级没有 supervisor 的旧连接需重连一次，此后无须重启 Codex 应用；桌面设置页也能通知当前项目的已接入连接更新。需要连同 supervisor 一起换新进程时，用桌面底部「一键重启」：它重启桌面服务，并把已注册 Cursor、Codex 配置里的 `CONDUCTOR_MCP_RELOAD` 换成新代次，让宿主重新拉起 Conductor MCP。这一步不重载 DSH 插件。重启失败修正原因后用新 request_id 重试，不改原生任务或重试预算。格式和边界见 references/protocol.md。

## 从计划推进到派发

用 `conductor_plan_apply` 提交需求、可执行任务及有向依赖。每个任务写清目标、允许改动的路径、排除范围、可核验的验收标准和交付位置约束；不要把只有口头标题的任务发给子 Agent。

执行端能加载子 skill 时，要求其使用 `conductor-worker`。无法发现该 skill 时，将下列引导直接放进每个任务的 `description`，由现有桥接随本次任务提示原样转发：

```text
你是本次 Conductor 子 Agent，按下方 task_id、attempt_id、实际 cwd、scope、out_of_scope 和 acceptance_criteria 执行。
只完成当前任务；不要重新启动主控规划/审查流程，不接管父聊天身份，不自行派发或验收。
保留原生工具、沙箱及审批；遇到缺失信息或权限阻碍如实报告，不猜测授权。
全部操作结束后，将真实交付写入本次 delivery_path，使用 report_format 的字段及本次 task/attempt 标识。
未执行的命令不要填成功退出码，未满足的标准标记 ok=false；交付就绪不代表父 Agent 已验收。
最终聊天回复简述结果、阻碍及交付文件位置。
```

计划保存后读取 `graph.ready`，逐项调用 `conductor_dispatch`，保留返回的 `task_id / attempt_id / workspace / dispatch_ref`。在配置允许的容量内派发独立任务；硬依赖任务等上游 **accepted** 后再派发。工作区重叠或 shared 模式不能靠增加并发绕过隔离。

用户确认旧任务已作废时，取消本身不会解除硬依赖；plan_apply 省略旧边也不会删除它。先读取 graph，再对每个受影响的、从未派发的 pending/ready 下游调用 `conductor_dependencies_update(request_id, task_id, expected_blockers, blockers, reason)`。expected_blockers 是当前全部硬前置，blockers 是替换后的完整集合；保留仍需要的前置，明确全部撤销才传 []。先正常规划真正的替代任务，再将旧前置替换为它，等待替代任务 accepted 后继续。服务端检查所有权、排空/审批、无环和并发冲突，保留软边及旧取消记录/尝试/预算并记录审计；不借此恢复 cancelled task_id 或自动续跑。dependency_conflict 先重新读图再用新 request_id；dependency_frozen 不改已执行下游；dependency_source_busy 继续观察原执行。格式见 references/protocol.md。

同一操作重试沿用原 `request_id` 和完全相同的参数；新操作用新 ID。`dispatch_unknown`、网络超时、`timed_out=true` 或 `resubmit=false` 均不能作为再发一次任务的理由。先 `status`，需要恢复观察时 `reconcile` 原任务。

## 跟踪、审批、验收

- 用 `conductor_wait` 有界等待，0–50 秒，通常 30 秒。超时继续跟踪原 ID；不要因此取消、整改或换尝试。`blocked` 可能仍有活跃原生执行，先看 `blocked_reason`、原生会话及审批收件箱。
- 审批交互先展示本次完整动作、目录与原因，等待用户明确决定，再按服务器返回的 `approval_id / fingerprint` 调用 `conductor_approval_decide`，原文记录 `user_reply`。普通实施授权不等于提权许可；`decided` 不等于原生动作成功。没有审批插件时使用原生审批入口，不伪造请求或回执。
- `completed` 后调用 `conductor_delivery_get`，核对交付与当前 attempt 一致。读取真实文件、差异和日志；任何 `checklist.ok=false` 都按未满足处理，不用子 Agent 的“通过”代替独立复验。
- 用独立 Harness 的 reviewer 调用 `conductor_review_start`，在返回的审查快照上复验，然后 `conductor_review_submit`。accept 使用父 Agent 实际核验的、存在且非空的日志/差异证据，完整路径指向本次工作区；不要把示例路径或子 Agent 自报退出码充作证据。验证改变了源码时重新开始审查。
- 模型繁忙、限流、传输或配置失败先读 runtime.failure_class、drained、retry_at、error_path 和实际路由。只有已失败、排空且退避期结束的尝试才用 `conductor_retry(request_id, task_id, expected_attempt_id)` 准备新 attempt，再按 ready 派发；不调用 rework 消耗质量整改额度，不自动换模型。相同 provider/model 的冷却不代表其他模型也不可用；原生重试次数为 null 表示未能确认，不能填 0。
- 任务已是 cancelled 时不要调用 retry。原生状态同为 cancelled、drained=true、无待审批且无待消费请求时，在用户明确同意继续该任务后调用 `conductor_resume`，逐字记录 user_reply。它保留旧尝试和两类预算，不自动派发，也不把取消记成零工具失败。共享或单写入时若另有执行，停止并报告 resume_busy。新尝试派发时使用恢复当下冻结的 DSH 路由。
- `upstream_request_rejected`（明确的 403/invalid_request_error/request illegal/11140 组合）需要先 `conductor_failure_reassess(request_id, task_id, expected_attempt_id, reason)`。由服务端验证当前原生证据、排空、零工具调用、无审批、所有权和配置，新增审计记录；不修改旧 state/分类，不创建新尝试，不消耗预算。recovery_allowed=true 后才能用现有额度 retry，配置/证据/规则变化需重新评估。普通 403、upstream_denied 或未确认原因不能套用此流程；不要把所有上游拒绝解释为登录失效。
- 重试报错分别处理：retry_not_drained 继续观察原执行；retry_reassessment_required 先重评估；retry_assessment_stale 按当前证据重评估；retry_failure_class 停止并诊断该类别。不能重复使用之前已返回错误的 request_id 期待新结果，新操作用新 ID；已有剩余额度不再追加。
- 新任务的基础设施重试预算取建任务时的 infra_retry_limit（默认 2）；旧任务迁移为 0，现有次数不重置。额度耗尽时不能换 task_id、改 SQLite 或只改默认值绕过。仅用户明确追加次数后才调用 `conductor_retry_authorize`，逐字记录本次 user_reply。普通修复授权或“试试其他模型”不能自行变成预算授权。
- reject 写可执行的 findings。代码质量整改且原执行已结束时，用 `conductor_rework` 获取新 attempt；返回 ready 后仍需 dispatch。遵守次数限制，不把未知/审批中的原执行当成已结束。路由配置省略 reasoning_effort 保留现值，显式 null 表示不声明，不能改成 off/high；新 attempt 使用自己的执行选项快照，保留旧 prompt 与历史报告。
- 每次 accepted 后检查新解锁的 ready 队列，继续派发。需求完成标记只在关联任务均已验收后更新。

交付时说明已验收、取消和仍需用户处理的任务，以及工作区/结果位置。accepted 不等于已合入主工作区或已发布；用户目标需要集成时，按已授权的仓库流程集成并复验。不要把后台执行回执当作完整目标达成。
