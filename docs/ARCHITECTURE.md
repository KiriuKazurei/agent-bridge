"""Conductor 架构说明。

Conductor 是独立于 Herdr 的编排服务。Herdr 只负责 pane 和 agent 的生命周期；需求、任务 DAG、派发幂等和验收账本都在项目目录的 `.conductor/ledger.db`。
"""

# 角色

- **主控（Brain）** 通过 stdio MCP 维护需求、拆任务、派发和跟踪。主控可以发起验收，但不能靠执行器的 `completed` 把任务写成 `accepted`。
- **执行器（Executor）** 在 Herdr pane 里干活。MVP 默认是 DSH。Pi、WorkBuddy 和可选的 Agent Intercom 走同一套适配器注册表。
- **验收者（Reviewer）** 默认是 `codex:default`（主控当前会话提交结论）。也可以指定 `codex:pane`、`dsh:`、`pi:`、`workbuddy:` 或 `acp:`。验收 harness 必须和执行 harness 不同。
- **运行时** 是本机 Herdr。Windows 使用官方 stable 构建。Conductor 不 fork Herdr。

# 状态

`pending` 会在硬依赖都 `accepted` 之后变成 `ready`。`dispatch` 把 `ready` 收成 `running`。执行器交付被解析后变成 `completed`。只有 `review_submit accept` 才能进入 `accepted`，并解锁下游。`reject` 进入 `rework`，`rework` 工具再开一个 attempt 并回到 `ready`。

`completed` 不是 `accepted`。

# 幂等

每次变更都带 `request_id`。同一主控范围内，相同内容返回原结果；不同内容直接拒绝。进程崩溃后留下的空结果不会自动再执行。

# 多主控

启动参数里的项目路径、host、owner 和 session 不能被工具参数改写。`access=project_read_only` 只能读。另一个可写主控要派发或验收别人的任务，必须先有 `handoff`。读操作可以看到同项目的图和历史。

# 信任边界

账本是同一 Windows 用户下的 SQLite 文件。Conductor 不声称能挡住同用户的恶意进程。MCP 不提供任意 shell。只有 `review_commands` 里逐字列出的命令，才会在证据带 `execute: true` 时代为运行。

# 目录

```text
<project>/.conductor/config.toml
<project>/.conductor/ledger.db
<project>/.conductor/artifacts/
<project>/.conductor/plans/
```

适配器代码在 `conductor/adapters/`。DSH 不会挂载这份 MCP。
