# 原生桌面框架

Rust 标准库负责专属 Python 服务生命周期、仅 loopback 的 HTTP 传输及 C ABI；Qt 6 Widgets/Concurrent 负责原生界面与异步请求，Qt Svg 渲染随源码提供的 Ant Design 官方图标。Rust 没有第三方 crate，不需要联网构建。业务状态、调度和验收继续由 Python 核心与项目 SQLite 管理。没有浏览器内核。

本机已使用 Rust 1.89、MSVC 19.51、Qt 6.8.3 构建。Windows 使用安装的 PowerShell 7：

```powershell
.\scripts\build-desktop.ps1 -QtRoot 'D:\Applications\Qt\6.8.3\msvc2022_64' -Deploy
.\scripts\start-desktop.ps1
```

构建中间输出 `.run-data/desktop/build/`，精简运行目录 `.run-data/desktop/app/`，GUI 入口 `ConductorDesktop.exe`。界面含任务筛选/详情、需求、依赖、审批收件箱与连接设置；计划、派发、审查仍由主控聊天通过 MCP 完成。当前不是完整的聊天客户端或模型配置编辑器。设置页显示实际绑定，不擅自切换 provider/model。

任务工作台采用 Herdr 风格的 Agent 树与任务分屏，联动显示父子会话、依赖图和真实流程阶段；窄窗口使用标签页。使用与数据语义见 [WORKBENCH.md](../docs/WORKBENCH.md)。

Qt 使用动态链接。分发 Qt 运行库时应随包提供对应许可证/第三方声明并满足所用 Qt 发行许可；当前目录是开发运行产物，未宣称完成公开分发合规打包。架构参考 [Qt Widgets 官方文档](https://doc.qt.io/qt-6/qtwidgets-index.html) 与 [Rust staticlib 官方说明](https://doc.rust-lang.org/reference/linkage.html)。

启动时复用账本事务串行检查 `.conductor/approval-bridge.json`。旧 PID 仍存活或无法确认退出时拒绝接管；确认已退出后，将发现文件保留为 `approval-bridge.stale.json` 再创建新实例。正常退出自动移除本实例的发现文件，不结束其他进程。

“连接与设置 → 重启 Conductor 服务”会等待当前界面请求/审批决定结束，重新启动专属 Python 后端并恢复连接，保留窗口中的任务选择。按钮显示忙碌状态并防止重复点击，失败后可重试；任务和审批不自动处理。当前项目的新版 MCP supervisor 会在各自调用完成后更换工作进程，其他项目不受影响。正在运行的 DSH/Herdr 原生任务继续执行，DSH 插件本身不重载。

窗口底部的「一键重启」执行同样的桌面重启，并额外把已注册的 Cursor `mcp.json`、Codex `config.toml` 中 Conductor 条目的 `CONDUCTOR_MCP_RELOAD` 换成新代次。两个配置先完成解析；写入失败时恢复本次已写入且未被其他程序再次修改的配置。Cursor 监视配置后会重新拉起 Conductor MCP；Codex 在下次读取配置时使用新代次。其他 MCP 服务器的配置值保持不变。请求回执复用已有持久幂等账本，A/B/A 重放也不再次修改代次；失败后重试用新 request_id。DSH 插件不重载。主控也可用 conductor_restart 单独更新本连接，通过 runtime_tools/runtime_call 访问新增业务工具，不依赖宿主缓存刷新；首次从旧 MCP 升级需将旧连接重连一次，之后无需重启 Codex 应用。

审批插件接入见 [APPROVAL_BRIDGE.md](../docs/APPROVAL_BRIDGE.md)。当前 DSH 提权插件由用户另行开发；本项目提供协议与客户端，尚未把真实 DSH 提权接上或替用户批准。

自动截取实际加载的窗口（不触发审批或模型）：

```powershell
.run-data\desktop\app\ConductorDesktop.exe --project 'E:\AI\agent bridge' --source 'E:\AI\agent bridge' --python 'E:\AI\agent bridge\.venv\Scripts\python.exe' --smoke-output 'E:\AI\agent bridge\.run-data\ui\0.2.0\desktop' --smoke-close-ms 14000
```

验证范围、现有测试入口和未完成项统一见 [TESTING.md](../docs/TESTING.md)。

给现有 smoke 加 `--smoke-restart` 会真实点击上述按钮，再执行原工作台/窗口检查；额外输出 restart.json 和 restart-settings.png。验证后端 PID 改变且与新服务一致、任务/选择保留及自动重连，不点击允许或拒绝审批。

`--smoke-reload` 点击底部「一键重启」，写出 reload.json 和 reload.png。它使用进程环境中的 `CURSOR_HOME` / `CODEX_HOME`。验收时把这两个变量指到临时目录，避免改写用户主目录里的 MCP 配置。

可给上述 GUI 命令加 `--window-size 960x760` 检查窄窗口。`--smoke-output` 输出 workbench.png、navigation-collapsed.png、both-collapsed.png 和 workbench.json，检查整栏折叠/恢复、折叠后导航、Agent 灰色连线、筛选、空搜索结果、图节点鼠标点击、刷新选择保留、卡片重叠和内容边界；不执行审批。

Agent 树为主控 → 按 session ID 分组的子 Agent → 任务，执行尝试不另占一层；双击主控/子 Agent 名称行进行两级折叠，无 ＋/－ 按钮，保留三档概览。现有 smoke 的 hierarchy.json 验证实际单击筛选、双击折叠、左右键、刷新保持、父子折叠独立、汇总展开、未派发任务和隔离的第二主控 UI 夹具。截图 child-tasks-collapsed.png、controller-collapsed.png、agents-only.png、controllers-only.png 展示不同层级；模拟第二主控只在内存视图内，不写入真实账本或派发任务。

窗口使用同背景色的自定义顶区，三个窗口按钮贴紧右上角。现有 smoke 同时输出 chrome.json、chrome-restored.png 和 close.json，实际点击最大化/还原/最小化按钮，检查 Windows 拖动/缩放命中与最大化工作区；`--smoke-close-ms` 经关闭按钮正常退出窗口。正常交互时保留系统应用名称供任务切换使用。


2026-10-26 组合布局：导航参考选定草图 1、Agent 栏参考草图 3、工作区参考草图 2。任务使用水平切换条，中央执行时间线/依赖/原始记录与右侧摘要分离；窄窗以标签保持可读。会话迁移支持原生会话选择、人工文件、检查预览、离线导出及 Codex → DSH 原生导入。`--smoke-transfer <合成 JSONL 绝对路径>` 在原 smoke 中检查选择器、预览/导出与原生导入按钮，输出 migration.json/migration.png；应只在隔离项目使用，导出落该项目 `.conductor/session-transfers/`。桥接对话框的两端会话选择由同一 smoke 读取原生夹具检查，额外输出 native-bridge-picker.png；这些 GUI 检查不会点击真实导入/桥接。原生持久化回读由现有 Node 合同测试负责。

连接与设置提供“连接状态 / 运行与配置”标签。连接状态采用两列品牌图标、名称、圆点和会话计数；点击 Harness 查看会话，单击读详情、双击展开。被动观察 DSH/MCP 心跳，Codex 另只读原生轮次的执行/完成/中止事件；选中 Codex 可点击“验证 Codex 状态”。只有登记/历史但无证据时保留未验证；桥接调用与模型执行分别显示，不调用模型。原 GUI smoke 输出 connections.json/connections.png，有 Codex 登记时自动覆盖 Codex 主动验证；完整说明和测试范围见 docs/WORKBENCH.md、docs/TESTING.md。品牌图标来源与许可证位于 qt/icons/brands，部署时保留。
