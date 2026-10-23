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

启动时 `.conductor/approval-bridge.json` 以独占方式创建，只允许一个桌面审批服务。正常退出后自动移除。异常遗留时先核对其中 PID 的真实命令行与服务状态，再处理该发现文件，不能按 PID 盲杀或自动接管仍运行的实例。

审批插件接入见 [APPROVAL_BRIDGE.md](../docs/APPROVAL_BRIDGE.md)。当前 DSH 提权插件由用户另行开发；本项目提供协议与客户端，尚未把真实 DSH 提权接上或替用户批准。

自动截取实际加载的窗口（不触发审批或模型）：

```powershell
.run-data\desktop\app\ConductorDesktop.exe --project 'E:\AI\agent bridge' --source 'E:\AI\agent bridge' --python 'E:\AI\agent bridge\.venv\Scripts\python.exe' --smoke-output 'E:\AI\agent bridge\.run-data\ui\0.2.0\desktop' --smoke-close-ms 14000
```

验证范围、现有测试入口和未完成项统一见 [TESTING.md](../docs/TESTING.md)。

可给上述 GUI 命令加 `--window-size 960x760` 检查窄窗口。`--smoke-output` 另输出 workbench.png、navigation-collapsed.png、both-collapsed.png 和 workbench.json，检查两处折叠/恢复、折叠后导航、Agent 连线树始终展开、Agent 范围筛选、空搜索结果、图节点真实鼠标点击、刷新选择保留、卡片重叠和内容边界；不执行审批。

窗口使用同背景色的自定义顶区，三个窗口按钮贴紧右上角。现有 smoke 同时输出 chrome.json、chrome-restored.png 和 close.json，实际点击最大化/还原/最小化按钮，检查 Windows 拖动/缩放命中与最大化工作区；`--smoke-close-ms` 经关闭按钮正常退出窗口。正常交互时保留系统应用名称供任务切换使用。
