# 把 Codex 接上 Conductor

在 Conductor 仓库里安装可编辑包，然后让 Codex 启动 stdio MCP。`--project` 是被编排的仓库，不是 Conductor 源码目录，除非你就是在编排它自己。

```powershell
cd "E:\AI\agent bridge"
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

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

第一次 `conductor_connect` 会在目标项目下创建 `.conductor/`。默认执行器是 `dsh:profile=headless`，默认验收者是 `codex:default`。

## 主控一轮最小调用

1. `conductor_connect`
2. `conductor_plan_apply`：写入需求、任务和 `blocks` 边。
3. `conductor_graph_get`：只派发 `ready` 里的任务。
4. `conductor_dispatch`：立刻返回，任务变为 `running`。
5. `conductor_status` / `conductor_delivery_get`：读到 `CONDUCTOR_DELIVERY` 后任务变为 `completed`。
6. `conductor_review_start`：默认由当前 Codex 会话验收。
7. `conductor_review_submit`：`accept` 时至少给一条可核验证据（退出码为 0 的命令、日志路径或 diff 路径）。
8. 下游任务这才会进入 `ready`。失败则 `reject`，再 `conductor_rework`。

执行器 pane 里不要配置这份 MCP。

## 换一个主控

再起一个进程，使用不同的 `--owner` 和 `--session-id`。只读观察用 `--access project_read_only`。要让它接手任务，原主控调用 `conductor_handoff`，`to_host`、`to_owner`、`to_session_id` 必须和对方启动参数一致。

## Herdr pane

Conductor 在配置仍是 `herdr` 时，会优先调用仓库里的 `third_party/herdr/current/herdr.exe`。

在目标项目 `.conductor/config.toml` 写入已经存在的 pane：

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
