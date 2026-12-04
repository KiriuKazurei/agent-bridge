# Agent Bridge v2.0

极简、直接、无过度防御的多 Agent 任务路由与监控桥接器。

支持 **Antigravity / Cursor / Codex / Claude Code** 四端互联：
- **发派端（Controller）**：通过极简 9 工具 Stdio MCP 直接派发任务、查进度、收结果、强杀中止。
- **执行端（Executor）**：双模运行——本地有 CLI 时直接拉起子进程并接管进程树（`codex exec` / `cursor-agent` / `claude` / `agy`），也可通过 MCP（`worker_poll` / `worker_progress` / `worker_complete`）托管接单。
- **双向主动探针（Active Probe）**：后台持续采样发派端与执行端的原生会话状态、OS 进程存活、日志输出活跃度、静默/死循环检测，异常退出自动回收。
- **Qt 6 + Rust 原生四视图桌面端**：
  1. **任务列表**：状态统计、路由简标、探针活跃灯、行内一键**中止**与**重跑**。
  2. **执行进度**：按类型、状态和摘要查看实时事件，选中命令或工具可读完整输出，另可查看原始 stdout、stderr、探针状态及中止或重跑任务。
  3. **转发路由**：核心可视化展示**「哪个模型指挥哪个模型」**（含品牌图标、模型名、CLI/MCP 链路箭头、模型组合矩阵与历史流水）。
  4. **一键部署 MCP**：四端（Antigravity / Cursor / Codex / Claude Code）独立滑块开关启停与 Stdio Handshake 连通性自检。

## 快速开始

### 1. 构建并启动 Qt 6 原生桌面端

```powershell
.\scripts\build-desktop.ps1 -QtRoot 'D:\Applications\Qt\6.8.3\msvc2022_64' -Deploy
.\scripts\start-desktop.ps1
```

### 2. 一键部署 MCP（GUI 或命令行均可）

在桌面端进入 **「一键部署 MCP」** 拨动各客户端的独立滑块开关即可部署或卸载，或直接命令行执行：

```powershell
.\.venv\Scripts\python.exe scripts\deploy-mcp.py status
.\.venv\Scripts\python.exe scripts\deploy-mcp.py install --host all
.\.venv\Scripts\python.exe scripts\deploy-mcp.py probe
```

### 3. 精简 MCP 工具一览（共 9 个）

| 工具名 | 角色 | 说明 |
| --- | --- | --- |
| `bridge_dispatch` | 发派端 | 直接在当前项目目录派发任务（支持指定目标端、模型、Provider、推理强度、CLI/MCP 模式与发派端模型） |
| `bridge_status` | 发派端 | 查询任务列表或单个任务状态、探针活跃度与最新日志尾部 |
| `bridge_wait` | 发派端 | 有界等待一个或多个任务完成 |
| `bridge_cancel` | 发派端 | 立即中止任务（Windows Job Object / 进程树强杀或标记 MCP 取消） |
| `bridge_probe` | 发派端 | 主动采样并返回发派端与执行端的实时进度、活跃度与路由概览 |
| `bridge_models` | 发派端 | 检查四端 CLI/MCP 状态并发现本机 Codex 及第三方注入模型目录 |
| `worker_poll` | 执行端 | 刷新在线心跳并认领 MCP 队列任务 |
| `worker_progress` | 执行端 | 上报当前执行阶段与进度文字 |
| `worker_complete` | 执行端 | 回报任务完成/失败及文本结果 |

### 4. 生命周期策略（`attached` / `detached`）

每个任务都可以指定 `lifecycle` 策略，监管进程会在退出时原子写入 `.exit.json` 供探针与任意入口幂等对账，不再因 MCP 进程退出或重载丢失结果：

| 入口 | 默认策略 | 说明 |
| --- | --- | --- |
| MCP `bridge_dispatch` | `attached` | 跟随派发它的 MCP 实例；MCP 关闭/崩溃时自动终止本实例自有任务（状态记为 `cancelled`） |
| CLI `dispatch --wait N` | `attached` | 跟随 CLI 进程；Ctrl+C 或超时退出即终止（传 `--lifecycle detached` 可在后台继续跑） |
| CLI `dispatch`（不带 `--wait`） | `detached` | 提交后立即返回，任务独立运行 |
| Desktop GUI 派发 / 重跑 | `detached` | 关闭桌面端不影响运行中的任务 |

> 需要跨宿主重载运行的长任务，请在 `bridge_dispatch` 或 CLI 中显式指定 `lifecycle="detached"`。

### 5. 轻量一次性 CLI（`agent-bridge`）

无需常驻守护进程，直接复用 `BridgeMcpServer` 核心并输出 JSON 到 stdout（适合 Skill 回退、脚本与 CI）：

```powershell
agent-bridge dispatch --executor codex --project "E:\proj" --prompt-file task.md --wait 45
agent-bridge status [TASK_ID] --project "E:\proj"
agent-bridge wait TASK_ID... --timeout 45 --project "E:\proj"
agent-bridge cancel TASK_ID --project "E:\proj"
agent-bridge models --project "E:\proj"
agent-bridge probe --project "E:\proj"
```

也可以直接运行 `.\.venv\Scripts\python.exe -m conductor.cli ...`。退出码约定：`0` 成功/已提交，`1` 任务失败/已取消，`2` 参数或业务错误，`3` 等待超时。

## 测试

版本管理的回归用例位于 `tests/test_version_manager.py`，覆盖慢速 CLI、重复检测、远程超时以及更新和回退。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

> 历史版本 `v0.2.2` 已完整保留在 Git 分支 `archive/v0.2.2` 与标签 `v0.2.2-archive` 中。
