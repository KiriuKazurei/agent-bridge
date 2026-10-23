# Conductor · Agent Bridge

现有 Codex 聊天负责计划与独立验收，DSH Desktop 和 Herdr 中的 Pi 等执行器完成任务。项目保存需求、依赖 DAG、每次执行与审查记录，并提供本地观察面板。

实现版本 **0.2.0**。当前工程/契约验证与尚未完成的真实 Harness 验收分别见 [测试说明](docs/TESTING.md)。未连接的执行端会明确报不可用。

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
.\scripts\start-panel.ps1
```

打开启动命令输出的完整本机地址。面板只负责观察；Codex 中使用 Conductor MCP 创建计划、派发、等待、审查与整改。现有 MCP 进程需要重载才能获得 0.2.0 的新对象 schema 和工具。

- [架构与优化方案](docs/IMPLEMENTATION_PLAN.md)
- [Codex 设置](docs/CODEX_SETUP.md)
- [DSH Desktop 插件](plugins/conductor-dsh/README.md)
- [测试与验收](docs/TESTING.md)
- [Rust / Qt 原生工作台](desktop/README.md)：`scripts/build-desktop.ps1 -Deploy` 后使用 `scripts/start-desktop.ps1`。
- [任务工作台布局与进度语义](docs/WORKBENCH.md)：Agent 调度树、任务窗格、依赖图和交付摘要联动。
- [父聊天与桌面审批协议](docs/APPROVAL_BRIDGE.md)：当前发送到 Codex 所属主控聊天，DSH 原生提权插件由用户接入。

独立 worktree 以已提交 HEAD 为基线，不覆盖原目录未提交工作。桥接可在自己创建的任务分支保存结果，不自动合并、推送或清理用户分支。当前项目已绑定用户选择的 DSH 会话与 `agent2 / ds-4.1-f`；原生文件、默认沙箱 PowerShell、取消、并行和依赖集成已完成真实验收。其他项目需要自行配置会话与模型。子会话权限审批的展示限制见测试说明；Pi 实机联调按用户要求暂缓。
