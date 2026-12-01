# Agent Bridge v2.0

极简、直接、无过度防御的多 Agent 任务路由与监控桥接器。

支持 **Antigravity / Cursor / Codex / Claude Code** 四端互联：
- **发派端（Controller）**：通过极简 9 工具 Stdio MCP 直接派发任务、查进度、收结果、强杀中止。
- **执行端（Executor）**：双模运行——本地有 CLI 时直接拉起子进程并接管进程树（`codex exec` / `cursor-agent` / `claude` / `agy`），也可通过 MCP（`worker_poll` / `worker_progress` / `worker_complete`）托管接单。
- **双向主动探针（Active Probe）**：后台持续采样发派端与执行端的原生会话状态、OS 进程存活、日志输出活跃度、静默/死循环检测，异常退出自动回收。
- **Qt 6 + Rust 原生四视图桌面端**：
  1. **任务列表**：状态统计、路由简标、探针活跃灯、行内一键**中止**与**重跑**。
  2. **执行进度**：实时 stdout / stderr 滚动日志、探针遥测条、醒目**中止执行**与重跑按钮。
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

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

> 历史版本 `v0.2.2` 已完整保留在 Git 分支 `archive/v0.2.2` 与标签 `v0.2.2-archive` 中。
