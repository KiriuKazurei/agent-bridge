# 把 Codex 接上 Conductor

## 全局安装（推荐）

在桥接仓库使用已安装 Conductor 的 Python 环境执行：

```powershell
.\.venv\Scripts\python.exe scripts/install-codex-mcp.py --apply --replace-project-override
```

安装器只替换用户级 `~/.codex/config.toml` 的 `mcp_servers.conductor`，并移除本仓库覆盖同名服务器的固定绑定；原配置备份到 `~/.codex/backups/conductor-*`，其他服务器和设置保留。全局入口不固定项目，启动目录只用于加载桥接代码。无需给每个项目复制 MCP 注册，也不需要单独安装 Python 依赖。桥接仓库和 `.venv` 需保留在安装时的位置。

重载 Codex 的 MCP 连接或重启 Codex 后，每个主控聊天首次操作：

1. `conductor_describe`：未绑定时返回 `mode=global`。
2. `conductor_connect(project_path=当前项目绝对路径, session_id=当前真实Codex聊天ID)`。当前聊天 ID 可从 `CODEX_THREAD_ID` 获取；不使用示例静态 ID。每个 MCP 进程只接受一次项目/身份绑定，防止任务和审批串项目。
3. 在 DSH Desktop 打开同一项目。启用 `conductor-dsh` 的 `autoDiscover: true` 后，插件自动发现已有原生会话且存在 `.conductor/config.toml` 的项目，各项目使用独立 mailbox/lock，跨项目共用插件并发上限。
4. 首次选择执行路由时调用 `conductor_dsh_configure(session_id=DSH原生父会话ID, provider=明确选择的ID, model=明确选择的ID)`。已有配置保留；存在未结束/未验收的尝试时拒绝改路由。DSH 会话 ID 和 Codex 聊天 ID 是两种身份，不可混用。
5. 用 `$conductor-parent` 按已授权计划派发和独立验收。没有原生会话、插件未连接或缺少模型选择时明确报告，不自动换用 CLI、模型或其他项目。

以下固定项目注册仍兼容，用于明确需要限制为单项目的部署；一般无需再添加。

运行期间，桌面模型配置和 conductor_codex_configure 均可热切换项目 Codex 默认值。下一次派发自动读取新值，已派发的命令保留原参数。其他项目策略使用 conductor_configure / conductor_config_reload，并核对 describe.configuration 的磁盘与生效 revision。conductor_dsh_configure 允许已排空的失败任务更换未来路由，reasoning_effort=null 表示不声明。基础设施重试使用 conductor_retry，代码质量整改使用 rework，已有任务预算的调整需要明确授权和审计，详见 [通信标准](AGENT_PROTOCOL.md)。

用户确认旧任务已作废时，由持有任务所有权的原主控调用 conductor_dependencies_update 显式替换/撤销未执行下游的硬依赖。plan_apply 省略旧边和取消旧任务都不会自动删除依赖。已取消且原生排空的任务用 conductor_resume，不把取消记成基础设施失败。父子 skill 合同修订 7 包含 Cursor 主控、标准参数、冲突处理和验收边界，详见通信标准。Cursor 主控的安装见 [CURSOR_SETUP.md](CURSOR_SETUP.md)。

Conductor 的 stdio 入口现在保留一个 supervisor，业务工作进程可通过 conductor_restart 自重启并恢复原项目/主控绑定。桌面“连接与设置 → 重启 Conductor 服务”同时更新桌面后端，并通知当前项目的已接入 MCP 连接。底部「一键重启」还会把已注册 Codex `config.toml` 中 Conductor 的 `CONDUCTOR_MCP_RELOAD` 换成新代次，供宿主下次拉起 MCP 时使用。config_reload 仅刷新项目配置；重启不处理原生任务或审批，也不绕过活动任务的改配守卫。宿主缓存目录缺少新增工具时，使用 conductor_runtime_tools 查询最新 schema，再由 conductor_runtime_call 转发标准参数。首次升级前的旧连接没有这些能力，需要重连一次；此后业务代码更新不要求重启 Codex 应用。supervisor 自身代码升级和 DSH 插件升级仍有各自生命周期，不冒充业务工作进程重启。

> **0.2.0 更新：** 以下原有机器记录保留作追溯。当前实现采用 DSH Desktop 原生适配、独立 worktree 与本地面板；CLI profile/固定 pane 是旧的原型路径，不能当作当前推荐默认。优化后的完整约定见 [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)，DSH 配置见 [插件说明](../plugins/conductor-dsh/README.md)。

更新代码后重载现有 Conductor MCP 进程，确认 `conductor_describe.version` 为 `0.2.0`。当前聊天已缓存的工具类型可能仍是旧版；新进程的 `tools/list` 应把 tasks/requirements/evidence 等数组元素声明为 object。

派发后使用 `conductor_wait(task_ids=[原任务ID], timeout_seconds=30)` 保持当前回合等待，超时继续等原 ID。派发结果 unknown 时使用 `conductor_reconcile` 核对原尝试；不要换请求 ID 重发。取消可能先返回 cancelling，应继续观察到 cancelled。

运行 `.\scripts\start-panel.ps1` 可打开本地观察面板；它读取同一账本，后台跟踪正在运行的原任务。连接 DSH Desktop 必须先按插件说明配置真实父会话、provider、model。

## 0.1 原型的机器记录

以下窗格和 CLI 启动记录保留作历史追溯，当前桌面执行以顶部插件说明为准。

当前这台机器上的基本结构已经落在本仓库：

- Herdr 无界面服务在跑，工作区 `conductor`，标签 `bridge`。
- 左窗格 `shell` 是项目目录里的 shell，右窗格 `dsh`（当前 `w1:p2`）留给 DSH。
- `.conductor/config.toml` 指向这个工人窗格。本机还没有 `dsh` 命令，所以 `dsh_use_shell_launch` 先开着，窗格先保持空闲 shell。
- `.codex/config.toml` 已把 Conductor MCP 指到本仓库。用 Codex 打开这个项目即可调用。

重新拉起或在服务重启后刷新窗格编号：

```powershell
cd "E:\AI\agent bridge"
.\scripts\up.ps1
.\third_party\herdr\current\herdr.exe
```

第二条是打开 Herdr 界面并附到已经在跑的服务上。`--project` 目前就是 Conductor 自己，用来先把闭环跑通。

```powershell
cd "E:\AI\agent bridge"
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## 当前 MCP 连接

在目标项目的 `.codex/config.toml` 增加：

```toml
[mcp_servers.conductor]
command = 'E:\AI\agent bridge\.venv\Scripts\python.exe'
args = [
  '-m', 'conductor.mcp_server',
  '--project', 'E:\path\to\target-repo',
  '--host', 'codex',
  '--owner', 'main',
  '--role', 'brain',
  '--session-binding', 'user_bound',
  '--session-id', 'codex-main-1',
  '--access', 'write'
]
```

第一次 `conductor_connect` 会在目标项目下创建 `.conductor/`。新配置默认执行器是 `dsh:desktop`，默认验收者是 `codex:default`；旧配置保留原显式选择。Desktop 派发前需要插件及明确的 dsh_session_id、dsh_provider、dsh_model。

## 主控一轮最小调用

1. `conductor_connect`
2. `conductor_plan_apply`：写入需求、任务和 `blocks` 边。
3. `conductor_graph_get`：只派发 `ready` 里的任务。
4. `conductor_dispatch`：立刻返回，任务变为 `running`。
5. `conductor_wait` / `conductor_status` / `conductor_delivery_get`：原生执行已结束，且本次工作区交付 JSON 完整、标识一致后，任务才变为 `completed`。
6. `conductor_review_start`：默认由当前 Codex 会话验收。
7. `conductor_review_submit`：`accept` 时至少给一条可核验证据（退出码为 0 的命令、日志路径或 diff 路径）。
8. 下游任务这才会进入 `ready`。失败则 `reject`，再 `conductor_rework`。

执行器 pane 里不要配置这份 MCP。

## 换一个主控

再起一个进程，使用不同的 `--owner` 和 `--session-id`。只读观察用 `--access project_read_only`。要让它接手任务，原主控调用 `conductor_handoff`，`to_host`、`to_owner`、`to_session_id` 必须和对方启动参数一致。

## Herdr pane

0.2.0 的 CLI 隔离任务推荐 `herdr_pane = ""`，由运行时按任务分配窗格。旧配置不会被启动脚本重置；若沿用下面的固定 pane 示例，必须确保其 cwd 与任务工作区一致，否则会明确拒绝。

Conductor 在配置仍是 `herdr` 时，会优先调用仓库里的 `third_party/herdr/current/herdr.exe`。

以下固定 pane 设置只适用于明确选择的旧 CLI 路径；当前 worktree 默认应清空 herdr_pane。旧配置示例：

```toml
herdr_pane = "pane-id-from-herdr"
dsh_agent_kind = "dsh"
dsh_launch = "dsh headless"
dsh_use_shell_launch = false
review_commands = []
rework_limit = 1
single_active_worker = true
```

如果 Herdr 还不认识 `dsh` 这个 kind，把 `dsh_use_shell_launch` 设为 `true`，Conductor 会改用 `herdr pane run` 启动 `dsh_launch`。也可以用环境变量 `CONDUCTOR_HERDR_PANE` 覆盖 pane id。

实机安装步骤见 [ENV_CHECKLIST.md](ENV_CHECKLIST.md)。

## 原生工作台与父聊天审批

`scripts/start-desktop.ps1` 启动 Rust / Qt 工作台，读取相同项目账本。DSH 插件接入 [审批协议 v1](APPROVAL_BRIDGE.md) 后，`conductor_wait` 会返回 `attention_required`，也可用新增 `conductor_approval_inbox` 拉取当前主控聊天的请求。

主控必须展示完整动作、理由和执行目录，等待用户对该请求的明确允许/拒绝后，才调用 `conductor_approval_decide`，并记录用户原文。普通任务授权不能作为提权授权；没有用户答复时保持等待。桌面可独立处理同一请求，另一个入口随后不得覆盖。返回 decided 不等于原生已执行，要继续等待 native_ack。

这些新增工具需要重载 MCP 后生效；此连接采用拉取，不会主动唤醒空闲 Codex 聊天，也不等同于 Codex 原生系统审批卡。接收方跟随任务主控绑定，协议预留其他 Harness 接入。
