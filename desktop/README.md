# Agent Bridge 原生桌面端（Qt 6 + Rust）

- **Rust 静态库 (`desktop/src/lib.rs`)**：零第三方依赖，管理专属 Python API 服务生命周期与 loopback HTTP 通信。
- **Qt 6 Widgets (`desktop/qt/`)**：精简为 4 个核心视图：
  - `TasksView`（任务列表，支持行内直接中止/重跑）
  - `ProgressView`（实时日志与探针活跃度，支持直接中止）
  - `RoutingView`（模型指挥拓扑，聚焦「哪个模型指挥哪个模型」）
  - `McpDeployView`（Antigravity / Cursor / Codex / Claude Code 四端一键部署与自检）

## 构建与运行

```powershell
.\scripts\build-desktop.ps1 -QtRoot 'D:\Applications\Qt\6.8.3\msvc2022_64' -Deploy
.\scripts\start-desktop.ps1
```
