# 测试与验收

统一入口为项目 `.venv\Scripts\python.exe -m pytest`，复用现有 fixture 和 suites；没有新增任务专用 runner。测试不自动下载依赖、不调用模型、不安装 DSH 插件。

```powershell
New-Item -ItemType Directory -Force .run-data/tests/0.2.0 | Out-Null
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/current
```

仅在上次测试退出、目录确实为本套件生成物、路径与重解析点均核对后复用 basetemp。pytest 在 Windows 创建的 `*current` 联接属于临时输出，清理时不能沿联接扩展范围；不要清理 `.conductor/` 业务账本。受沙盒禁止的回环连接需要在允许 loopback 的进程中单独执行 panel suite，不得伪报通过。

| 能力 | 维护入口 | 实际边界 |
|---|---|---|
| DAG / 状态 / 需求 | test_dag、test_fsm_integration_mock | 模拟执行器，不代表模型质量 |
| 派发幂等、未知结果、占位竞争 | test_idempotency | 多线程与持久账本，不外发 |
| 主控所有权、计划修订、交接 | test_multi_brain | 同用户应用层权限 |
| 交付契约、Herdr argv/JSON、DSH mailbox | test_adapters、test_schemas | subprocess 假 CLI/临时队列；不等于 DSH 实机 |
| MCP 握手、工具发现、对象数组 | test_mcp_stdio | 真实 stdio 子进程，模拟运行时 |
| worktree、依赖集成与 Windows ACL 准备 | test_workspaces | 真实临时 Git 仓库与目录 ACL；不改用户项目 ACL |
| 本地面板 HTTP | test_panel | 真 loopback HTTP、临时账本；不等于可见 UI |
| 审批持久化、父聊天路由、争用与失效 | test_approvals、test_panel | 原生审批用夹具；覆盖真实 SQLite 多连接与 HTTP 三种令牌 |
| DSH 审批客户端 | 现有 desktop-plugin.test.mjs，由 test_adapters 调用 | 关联指纹、取消、回执和离线安装；不调用原生提权 |
| Rust / Qt 原生框架 | scripts/build-desktop.ps1；桌面 --smoke-output | 实际原生 Release、真实账本窗口与隔离审批夹具；不自动点击允许 |
| Agent 树、任务阶段、依赖与自适应窗格 | test_panel；现有 GUI --smoke-output；conftest.make_workbench_fixture | 验证历史父会话来源、多阶段与缺失元数据；GUI 检查真实筛选/节点点击/布局边界 |

`CONDUCTOR_HERDR_LIVE=1` 只启用真实 Herdr 连接/JSON 列表检查，不派发模型任务。真实 Harness 验收与测试夹具分开记录。

源码版本为 0.2.0；当前实现基于 HEAD 377497b 加工作区未提交改动。测试输出位于 `.run-data/tests/0.2.0/`，打包输出位于 `.run-data/packages/`，运行期状态位于项目 `.conductor/`，三者用途不同。定位现场和安装恢复备份暂时保留，不清理业务账本和任务 worktree。

## 2026-10-23 实际结果

- 最终现有套件：`CONDUCTOR_HERDR_LIVE=1`，`--basetemp .run-data/tests/0.2.0/dsh-final`，**49 passed**。含真实 Herdr 0.9.5 列表接口；其他 Agent 故障场景仍使用夹具。Windows 上不启用该标志时为 48 passed、1 skipped。离线安装器补验仍复用现有 Node 插件 suite，由原 pytest 入口运行，dry-run/备份/其他配置保留/拒绝覆盖均通过。
- Edge 独立 profile 真实渲染：`CONDUCTOR_PANEL_URL=面板完整地址 node tests/panel-browser.mjs`，1440/768/390 三个宽度均无页面异常、无页面横向溢出，能加载真实的 accepted/cancelled 任务及详情。截图、机器结果在 `.run-data/ui/0.2.0/`；这不是人工可用性验收。
- 最终安装包：`.run-data/packages/agent_bridge-0.2.0-py3-none-any.whl` 与 `conductor-dsh-0.2.0.tgz`。从 wheel 本身隔离导入，验证 UTF-8 schema/HTML 资源、新 stdio MCP 的 18 项工具与对象数组契约，并真实调用 wait 读取已 accepted 的下游任务；插件包源码与运行插件源码一致。尺寸与 SHA-256 见同目录 `package-verification.json`，均通过。
- 真实 DSH：用户选定的原生父会话 `session-41799b4b-3aee-478e-b493-3213f80894de`，provider `agent2`，model `ds-4.1-f`。插件已离线安装到当前 Desktop profile 并热加载，父会话保持可用。
- `live-dsh-file-20261023`：原生子会话 `session-173f8aa4-7109-4f43-95c7-e732b9aa63fb` 只使用 write 工具，写出真实文件和本次 JSON 交付。主控独立核对 UTF-8 字节、原生日志中的模型/工具/turn 完成、原目录隔离，再提交验收，状态 **accepted**。结果提交 `e0e2ea255b182aea7dff3ebe908d34860706a4ba` 只存在于自有任务分支。主控记录了交付摘要字节数 25 与实测 24 的 minor 偏差。
- 证据：`.run-data/native-live-result.json`；完整主控复验日志在该文件引用的工作区 `.conductor/artifacts/<attempt>/main-review.log`。原目录没有新增 `bridge-acceptance.txt`，没有合并或推送用户分支。
- 首次 shell 尝试 `live-dsh-20261023` 因 DSH Windows 沙箱 `SetNamedSecurityInfoW / Win32 5` 进入权限审批，用户在父聊天看不到该子会话请求。已通过原生取消等待 handle 排空后记录 **cancelled**，没有批准 danger-full-access，未计为通过。审批状态订阅从错误的同名 Cordis 事件改为实际 `session/event`，多请求等待/清空/恢复的回归已纳入现有套件；修正版本已热加载。
- 真实验收还发现 Git 2.56 在已有忽略目录下对排除 pathspec 报错；已改用 Git 文件列表、literal pathspec 与 NUL 输入保存自有任务提交。现有 worktree suite 已加入真实 `.gitignore` 与交付目录，修正后通过，原任务继续验收成功。

- Windows ACL 根因已通过实际 DSH 源码和重测确认：目录所有者的隐式权限不包含原生沙箱修改完整性标签需要的 WRITE_OWNER。桥接只在新建自有 worktree 保存原描述，并给现有所有者补齐可继承的该权限；非所有者、项目外重定向路径拒绝操作。只给根目录补权仍会让原有子目录拒绝写入，因此最终准备覆盖继承，不授予 FullControl，也不改主项目权限。
- `live-dsh-shell-20261023`：首个尝试 shell 启动成功但交付子目录拒绝写入，保留失败现场；确认执行已结束后，通过一次显式整改开启 a2。a2 在默认 workspace-write 沙箱中调用真实 pwsh，计算 6*7、写出 33 字节文件及实际日志，完整交付通过主控验收，状态 **accepted**。原生子会话 `session-d685982f-ca17-4169-8e8c-21ddd3ed811f`，无审批请求、无 sandbox escalation。主控记录了调试输出与原子替换声明的 minor 偏差；证据在 `.run-data/native-shell-live-result.json` 引用的日志中。
- 真并行 DAG：`live-dsh-parallel-a`、`live-dsh-parallel-b` 的不同原生会话同时处于 working，观察证据 `.run-data/dsh-parallel-observation.json`。主控分别核对文件字节和原生模型日志后 accepted；下游 `live-dsh-aggregate` 在上游验收前派发被拒绝，两项 accepted 后才解锁，其独立 worktree 自动合入两个结果提交，原生 DSH 读取上游并生成聚合文件，再由主控验收为 **accepted**。Windows Git 检出把上游 LF 转为 CRLF，因此同时核对上游提交 blob、工作区文本与最终产物严格 LF 字节；未改变全局 Git 策略。
- 全部真实任务均使用用户指定的原生父会话和 `agent2 / ds-4.1-f`，当前共 5 个 accepted、1 个 cancelled，没有遗留 running/blocked/cancelling 任务。完整工作流和审计在 `.run-data/dsh-workflow-result.json`、`.run-data/dsh-workflow-audit.md`。主分支 HEAD 仍为 377497b，原有未提交工作保留。

当前范围按用户最后指示收敛到 DSH，Pi 及双引擎联调暂缓。仍需人工验收的边界：DSH 独立 worktree 子会话的权限提升审批不保证出现在原父聊天；面板展示请求上下文及子会话 ID，但不代替原生审批。无法定位时应取消原尝试，不能关闭沙箱或换 ID 自动重派。默认沙箱的 shell 已正常执行，不依赖批准提升权限。

早前连接缓存曾为 0.1.0，后来重新连接已验证 0.2.0。新增审批工具后仍需再次重载连接；不能把旧连接的工具列表当成当前源码的能力。

## 原生桌面与审批框架增量验收

- Rust 1.89 / MSVC 19.51 / Qt 6.8.3 原生 Release 已构建，Rust 无第三方 crate。精简 `.run-data/desktop/app/` 为 **23,440,040 字节（约 22.4 MiB）**，不含已有 Python 环境。构建中间文件保留在 `.run-data/desktop/build/`，没有清理先前诊断输出。
- `--basetemp .run-data/tests/0.2.0/desktop-full`：**54 passed，1 skipped**；此轮未启用 Herdr 实机标志，不外发模型。新增 context 查询和客户端修正后，受影响 suites 复验 `.run-data/tests/0.2.0/desktop-contract-final`：**19 passed，1 skipped**。最终 stdio 工具发现/收件箱守卫及审批/HTTP 复验 `.run-data/tests/0.2.0/desktop-mcp-final`：**10 passed**。复用原 HTTP/插件/MCP suites；新增 test_approvals 独立负责长期审批领域契约，没有退役现有合法测试。
- GUI 实际加载主项目账本并截取窗口：`.run-data/ui/0.2.0/desktop/{tasks,approvals}.png` 与 result.json，7 个任务、6 个 accepted，无实际 pending 审批。隔离夹具项目在 `.run-data/ui/0.2.0/desktop-fixture/proj/`，其 capture 显示 1 个模拟请求、允许/拒绝按钮可用；该夹具不执行工具，不是 DSH 提权成功证据。正常关闭后发现文件被清理。
- MCP 现新增 `conductor_approval_inbox`、`conductor_approval_decide`，wait 返回主控所属待审批；持久化记录父聊天绑定、完整动作指纹、明确回复和原生回执。插件/人工/只读令牌分别验证。主控不会从普通任务指令推断提权许可。
- 待联调：用户新增 DSH 原生 approval/request 插件；真实请求到父聊天与 GUI、用户明确决定、原生服务放行/拒绝、匹配原生审计回执的全链路。当前 GUI 不包含聊天模型 loop 或计划编辑器；派发/验收继续在主控聊天操作。拉取接口不保证空闲聊天主动唤醒，其他 Harness 只预留路由契约。
- 最终 HTTP 错误响应及有限值 JSON 输入收口后，`.run-data/tests/0.2.0/desktop-http-final`：**7 passed**。该项是影响范围复验，不替代上面的全量与原生窗口证据。
- 既有 `.run-data/packages/` 下 Python wheel/插件 tgz 属于此前 18 工具版本，本次没有冒用它们证明新增审批功能。原生入口和新接口应使用当前源码运行；后续正式发布时统一重打包。

## Herdr 风格任务工作台

- 只修改桌面展示和 `/api/state` 的展示投影；复用现有 test_panel 和 GUI smoke 入口，新增公共夹具覆盖长标题、执行/阻塞/待验收/待依赖/取消、缺失原生会话标识。没有新增独立 runner、外发模型或改变审批协议。
- Python 影响范围：`.venv/Scripts/python.exe -m pytest tests/test_panel.py tests/test_approvals.py -q -p no:cacheprovider --tb=short --basetemp .run-data/tests/0.2.0/workbench-final`，**10 passed**。
- Rust/Qt Release 已构建。真实项目 `.run-data/ui/0.2.0/workbench/`；多状态夹具 `.run-data/ui/0.2.0/workbench-fixture/{capture,narrow}/`；空状态 `.run-data/ui/0.2.0/workbench-empty/capture/`。GUI 输出图片和 workbench.json，区分真实账本与演示夹具；演示不执行命令。
- 最终精简运行目录 **23,591,592 字节（约 22.5 MiB）**，不含 Python。真实账本显示 7 个任务、6 个已验收，以及 9 个调度/会话/执行关系节点；选中汇总任务可见 2 条前置依赖。程序哈希、窗口及交互结果记录在该目录下 runtime-verification.json，更新后的主工作台已打开。
- 已检查 Agent 筛选、无匹配搜索、依赖节点点击、刷新选择保留、卡片不重叠与内容边界。宽窗口 1500×940，窄窗口 960×760，空项目 1024×760；Qt 在实际 Windows DPI 下渲染。阶段进度不表示模型百分比，取消不计入验收分母；Agent 父子关系与任务依赖分别验证。
- 旧的 `.run-data/ui/0.2.0/desktop/` 是此前初版窗口证据；本轮图片以 workbench 目录为准。没有清理诊断记录、业务账本或用户任务。

## 灰阶主题、折叠与长名称增量验收

- Qt 原生主题采用 Ant Design 暗色/紧凑规范与官方 outlined SVG；Rust/Python 调度、审批和账本逻辑未修改。复用现有 GUI smoke，不新增测试套件或外发模型。
- Release 构建通过；同一套 GUI smoke 覆盖真实账本 1500×940、多状态夹具 1500×940 / 960×760、空项目 1024×760，四个窗口均正常加载并退出。每项结果仍在上节 workbench 目录，替换本入口自己的可再生产物。
- `agent_collapse_ok`、`navigation_collapse_ok`、`agent_tree_always_expanded`、`single_line_names_ok` 均通过。检查折叠/恢复宽度、刷新不展开、折叠导航仍可切页、任务选择保留；真实关系树有 8 条父子连线，使用 #595959 灰色，无节点展开箭头。
- 长名称夹具在宽/窄窗口均实际触发单行省略，完整值保留在 tooltip 和可访问名称；卡片边界、无重叠、筛选、空搜索及依赖节点鼠标切换均通过。实际查看灰阶展开、同时折叠与窄窗口截图，修正了 Qt delegate 换行转换造成的文字裁切。
- 新增 `navigation-collapsed.png` 和 `both-collapsed.png`；程序 SHA-256、部署字节数和四场景结果集中写入真实项目截图目录的 runtime-verification.json。主工作台会以普通启动方式重新打开；这些结果不等于用户主观视觉验收。
- 主项目首次重开遇到失效发现文件：确认记录 PID 已退出、端口离线后，将文件保存在 `.run-data/desktop/stale-approval-bridge.json`，没有接管活跃服务或修改业务账本。该文件包含本地连接凭据，不应对外分享。
- 图标修正复验：SVG 显式使用逻辑坐标绘制，导航和折叠按钮统一 16px 逻辑尺寸，缓存多个 DPI 的清晰图像。现有 GUI smoke 增加 `navigation_icons_ok` 与 icons.json，7 个官方图标在 1 / 1.25 / 1.5 / 2 DPR 下的 28 组尺寸与非裁切检查均通过；实际窗口 DPR 为 1.5，已查看展开和折叠截图。此轮只复验主项目 GUI，前述夹具截图仍属于上一轮。

## 自定义窗口顶区与贴角按钮

- 继续使用原 GUI smoke，不新增 runner 或模型调用。Windows 实际命中测试验证系统标题栏已去除、顶区拖动、按钮不进入拖动区域、左/上/右下缩放边缘；按钮固定在客户区 `(width - 132, 0)`，三个 44×32 逻辑像素控件无间隔。
- 首次窗口检查发现最大化工作区与还原尺寸失败，修正后复验真实账本 1500×940 和隔离多状态夹具 960×760；最大化/还原、最小化后恢复、原生双击最大化/还原、按钮贴角、原工作台交互检查均通过。实际窗口 DPI 为 1.5，最大化客户区为系统可用工作区 1707×1019 逻辑像素，没有覆盖任务栏。
- `chrome.json` 保存几何、命中和窗口状态结果；`chrome-restored.png` 为实际还原窗口；`close.json` 证明关闭按钮隐藏窗口。进程正常结束后专属发现文件清理；没有终止 DSH 任务、改变审批或业务账本。图片仍复用上节 workbench 与 workbench-fixture/narrow 目录。
- 拖动与边缘缩放验证的是 Windows 原生命中路由，未自动拖动系统鼠标；跨显示器不同 DPI、Windows Snap 悬停面板和人工视觉接受度未计为通过。
- 窗口按钮反馈复验：按用户要求全部移除焦点描边，三按钮统一灰色反馈。现有 smoke 从实际控件抓图，覆盖三个按钮的 Tab/鼠标/窗口激活焦点共 9 种情况，确认没有蓝色描边，并检查三者按下背景一致；`caption_focus_has_no_ring` 与 `caption_pressed_feedback_consistent` 均通过。主项目窗口生命周期和原工作台交互一并复验通过；未重复运行 Python suites 或无关夹具。
