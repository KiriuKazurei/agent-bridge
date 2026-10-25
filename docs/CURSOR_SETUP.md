# 把 Cursor 接上 Conductor

Cursor 是和 Codex 并列的主控 host。执行器仍是 DSH Desktop。Cursor 聊天 ID 用来标识父聊天，DSH 父会话 ID 用来派生子会话，两者不能混用。

## 全局安装

在桥接仓库执行：

```powershell
.\.venv\Scripts\python.exe scripts/install-cursor-mcp.py --apply
```

安装器只写入用户级 `~/.cursor/mcp.json` 的 `mcpServers.conductor`。其他服务器原样保留，变更前备份到 `~/.cursor/backups/conductor-*`。启动参数不固定项目，也不写 `--host`；host 在每次连接的 `conductor_connect` 里声明。桥接仓库和 `.venv` 需留在安装时的位置。

重载 Cursor 的 MCP 连接后，主控聊天首次操作：

1. `conductor_describe`。未绑定时 `mode=global`、`brain=null`。
2. `conductor_connect(project_path=当前项目绝对路径, session_id=当前环境 CURSOR_CONVERSATION_ID, host=cursor)`。不要使用 Codex 线程 ID、示例 ID，或下面的 DSH 会话 ID。一个 MCP 进程只绑定一次。
3. 在 DSH Desktop 打开同一项目。执行路由复用用户指定的已有原生父会话，不新开 DSH 父会话。

本机当前交接指定的 DSH 父会话是 `session-99d23124-6e6f-4a78-9849-da0f36f96525`，provider `agent2`，model `ds-4.1-f`，不声明 reasoning effort：

```json
{"session_id":"session-99d23124-6e6f-4a78-9849-da0f36f96525","provider":"agent2","model":"ds-4.1-f","reasoning_effort":null}
```

这条路由属于目标项目已有配置时不要重复改写；项目还没有路由时才调用 `conductor_dsh_configure`。有活动、审批或未知执行时服务端会拒绝改路由。

未显式填写 reviewer 的新任务使用 `cursor:default`。验收在当前 Cursor 聊天完成，不另起 Codex 进程。执行器保持 `dsh:desktop`，因此验收 harness 与执行 harness 仍然分开。

父聊天操作使用 `$conductor-parent`。取消且原生已排空的任务用 `conductor_resume`，不要用 `conductor_retry` 把取消当成失败。恢复不会自动派发，也不增加基础设施或质量整改次数。

当前聊天在 MCP 重载前看不到 `conductor_*`。没有这些工具时不要用其他子代理冒充已经接上。

## 一键重启

Conductor 桌面窗口底部的「一键重启」会重启桌面服务，并把用户级 `mcp.json` 里 `mcpServers.conductor.env.CONDUCTOR_MCP_RELOAD` 换成新代次。Cursor 会因此重新拉起 Conductor MCP，加载当前 supervisor 和工具目录。其他服务器的配置值保持不变。DSH 插件不在这次操作里重载。设置页的「重启 Conductor 服务」只更换工作进程，保留已经连上的 MCP。
