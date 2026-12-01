# Conductor · Agent Bridge

Codex 或 Cursor 聊天负责计划与独立验收，DSH Desktop 和 Herdr 中的 Pi 等执行器完成任务。项目保存需求、依赖 DAG、每次执行与审查记录，并提供本地观察面板。

实现版本 **0.2.2**。当前工程/契约验证与尚未完成的真实 Harness 验收分别见 [测试说明](docs/TESTING.md)。未连接的执行端会明确报不可用。

原生桌面可直接发现 Codex / DSH 会话：“连接与设置 → 选择会话桥接”选择两端会话和执行模型；“会话迁移”选择原生 Codex 会话、检查预览后“导入到 DSH”。导入使用 DSH 原生 Session/Persistence API，保留源文件，不自动请求模型。正在运行的旧 DSH 插件需先重载。能力、Magpie 参考及边界见 [会话迁移](docs/SESSION_MIGRATION.md)。

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
.\scripts\start-panel.ps1
```

打开启动命令输出的完整本机地址。面板只负责观察；Codex 中使用 Conductor MCP 创建计划、派发、等待、审查与整改。现有 MCP 进程需要重载才能获得 0.2.0 的新对象 schema 和工具。

全局接入：Codex 运行 `.venv/Scripts/python.exe scripts/install-codex-mcp.py --apply --replace-project-override`，重载后用 `conductor_connect(project_path=当前项目绝对路径, session_id=真实Codex聊天ID)` 绑定。Cursor 运行 `.venv/Scripts/python.exe scripts/install-cursor-mcp.py --apply`，重载后用同一工具并传 `host=cursor` 与当前 Cursor 聊天 ID。DSH 插件启用 autoDiscover 后可服务多个项目；每个项目单独选择原生父会话/provider/model。Cursor 继续使用已有 DSH 父会话，不另开一个。详见 Codex 设置与 Cursor 设置。

- [架构与优化方案](docs/IMPLEMENTATION_PLAN.md)
- [Codex 设置](docs/CODEX_SETUP.md)
- [Cursor 主控](docs/CURSOR_SETUP.md)
- [DSH Desktop 插件](plugins/conductor-dsh/README.md)
- [测试与验收](docs/TESTING.md)
- [Rust / Qt 原生工作台](desktop/README.md)：`scripts/build-desktop.ps1 -Deploy` 后使用 `scripts/start-desktop.ps1`。
- [任务工作台布局与进度语义](docs/WORKBENCH.md)：Agent 调度树、任务窗格、依赖图和交付摘要联动。
- [父聊天与桌面审批协议](docs/APPROVAL_BRIDGE.md)：当前发送到 Codex 所属主控聊天，DSH 原生提权插件由用户接入。
- [父 Agent skill](skills/conductor-parent/SKILL.md)：`$conductor-parent` 指导计划完成后派发、跟踪原尝试和独立验收；[子 Agent skill](skills/conductor-worker/SKILL.md)：`$conductor-worker` 指导接单、执行和 JSON 汇报。两个目录可独立复制到支持本地 skill 的 Harness；不能发现子 skill 时，父 skill 提供随任务发送的执行引导。
- [父子通信标准](docs/AGENT_PROTOCOL.md)：可直接参考的计划、派发、等待、任务信封、完整/未完成交付、验收和审批模板。维护后运行 `python scripts/sync-agent-skills.py` 更新两个 skill 的合同副本，`--check` 只检查漂移。

独立 worktree 以已提交 HEAD 为基线；检测到未提交或未跟踪源码时拒绝派发，需明确选择 shared 串行或由用户准备提交基线，不覆盖原目录工作。桥接可在自己创建的任务分支保存结果，不自动合并、推送或清理用户分支。当前会话与模型以各项目的 `.conductor/config.toml` 为准；原生文件、默认沙箱 PowerShell、取消、并行和依赖集成的既有验收见测试说明。其他项目需要自行选择会话与模型。子会话权限审批的展示限制见测试说明；Pi 实机联调按用户要求暂缓。
