# 任务工作台

原生 Qt 工作台参考 [Herdr 的工作区/窗格结构](https://herdr.ink/docs/concepts) 与项目使用版本的 [sidebar / panes 源码](https://github.com/herdrdev/herdr/tree/v0.9.5/src/ui)。采用持续可见的 Agent 树、任务分屏、明确状态和可拖动分隔线，继续使用现有 Rust 连接层、Python 核心和 SQLite。

## 视图与交互

- 左侧 **Agent 会话**：主控 → 按 session ID 分组的子 Agent → 任务。同一主控、同一 Harness 绑定的执行会话归为一个子 Agent，直接列出任务；原生子会话和执行尝试不再单独占一层，详细记录保留在任务详情。缺失会话标识的任务直接挂在主控下，不凭空创建 Agent。灰色直角连线表示关系，无箭头或 ＋/－ 按钮；双击主控或子 Agent 名称行折叠/展开。独立搜索框可按 Agent、会话或任务名称筛选树。
- 主控可收起整组子 Agent 与任务，子 Agent 可单独收起所属任务。主控显示当前子 Agent 数量与任务总数，子 Agent 显示会话标识与任务数；子级折叠状态在父级重新展开后保留，刷新不自动展开。多个主控各自独立，计数和归属来自同一账本投影；同名主控追加会话标识区分。
- 层级选择器提供 **显示任务 / 仅看 Agent / 仅看主控**，还可逐节点自定义；新到达的 Agent 和任务遵循当前概览层级。单击名称筛选任务，双击主控或子 Agent 折叠/展开，左右键同样可用；“所有 Agent”恢复范围，“历史会话”显示已替换执行会话及其关联任务。若当前筛选节点被祖先收起，筛选提升到该可见祖先；当前任务选择保留。
- 中央顶部使用可水平滚动的紧凑任务切换条，显示名称、执行器和状态；选中任务自动滚入可见范围。颜色配合文字，不靠颜色区分状态。主控/原生会话 ID 可在详情或提示中查看。
- 折叠同步右侧：任务卡片收为 Agent 汇总卡片，保留任务数、验收与需关注数量；点击汇总卡片展开。仅看 Agent 时，未派发任务也收为主控汇总，可单独展开；没有凭空创建执行 Agent。选中任务被收起时，依赖和详情同步隐藏，展开后恢复；顶层进度与账本不受影响。
- 中央活动标签提供 **执行时间线 / 依赖关系 / 原始记录**。依赖图箭头表示前置任务 → 后续任务，实线为硬依赖、虚线为软依赖；默认显示选中任务及直接上下游。点击节点或摘要里的链接会切换任务，并同步高亮 Agent 路径。
- 宽窗口右侧 **任务摘要** 优先显示阻塞原因、上下游、交付摘要与验收条件，路由元数据置后；完整 JSON 留在“原始记录”。选择和滚动位置在刷新时保持。
- 导航底部按钮或 **Ctrl+B** 在完整导航与 64px 图标栏间切换；折叠后保留页面入口、提示与可访问名称。工具栏按钮或 **Ctrl+Shift+B** 收起/展开 Agent 栏，恢复收起前的宽度。折叠不改变筛选或当前任务，刷新不重新展开；布局状态保留在当前窗口内。
- 名称与路径保持单行，空间不足用省略号显示；悬停查看完整值。Agent 树、卡片标题、当前任务标题、范围标题与依赖图节点均遵守这一规则；正文和完整审批命令继续支持换行、滚动阅读。Agent 连线为低强调灰色 #595959。
- 系统标题栏不再占用额外高度；品牌区和页面标题向上延伸，背景保持统一。最小化、最大化/还原、关闭按钮独立固定在窗口右上角，顶部/右侧零留白。顶部空白及品牌文字可拖动，双击切换最大化；窗口边缘保留 Windows 原生缩放命中区。按钮可用 Tab 聚焦、空格激活，最大化时避开任务栏，关闭沿用原服务退出流程。
- 按用户要求，三个窗口按钮统一使用灰色悬停/按下反馈；鼠标、键盘或窗口还原带来的聚焦均不绘制蓝色边框，键盘激活能力保留。
- 窄窗口把执行活动与当前任务摘要切成标签页，Agent 栏开关收为带提示的图标，为搜索框保留宽度；拖动分隔线可调整空间。Ctrl+F 查找，Esc 清空条件；原生 Tab/方向键/Enter 可用于树、任务按钮、标签及摘要链接。
- 左侧 **会话迁移** 打开独立分页：上方从原生会话列表或文件选择来源、目标与分支，中间全宽“消息预览 / 兼容性与损失”标签，底部导出及“导入到 DSH”。Codex 历史可创建 DSH 原生会话，工具降为历史参考；不会自动请求模型。具体能力见 [SESSION_MIGRATION.md](SESSION_MIGRATION.md)。审批为空时展示明确空状态；有请求时沿用原审批流程。

树线和任务依赖是两种关系。任务 B 依赖任务 A，不代表 B 的 Agent 是 A 的子 Agent。原生父会话使用当次 attempt 持久化的请求读取；旧记录缺失时显示“未记录”，不会用当前配置补成历史关系。

## 进度含义

底部计数集中展示总任务、执行中、需关注、已验收、已取消与待审批，不在顶部重复占高。

时间线从真实任务、尝试、原生观察、交付和主控审查记录展示计划/派发/执行/交付/验收，不估算模型完成百分比；缺失时间显示“时间未记录”。等待上游、派发结果未知、执行阻塞、交付异常和等待主控验收分别展示；completed 不会显示成 accepted。

## 连接与设置

“连接状态”使用两列 Harness 条目：真实品牌图标、名称、状态圆点和已列出的会话记录数。绿色表示当前有在线证据，灰色表示尚未验证，黄色表示过期/离线/异常；悬停及可访问名称提供文字状态。Conductor 的绿点仅代表桌面 API 响应，不代表主控聊天在线。

点击 Harness 查看其会话，单击会话查看完整 ID、目录、原生父会话、运行证据和关联任务；双击可打开独立详情窗口，同名主控追加短会话 ID 区分。列表合并原生发现和在线证据，未连接也可看到本项目的原生会话。只有身份登记/历史执行而无运行证据时显示“未验证”，不会借用其他会话的绿点。计数包含历史，不是在线会话数。“选择会话桥接”选择 Codex / DSH 根会话及 provider/model；原生恢复回读通过后才保存未来任务路由，旧尝试保持冻结路由与归属。原生列表不含对话正文。

默认每次桌面刷新被动读取 DSH 和已绑定主控的 MCP 心跳，超过 10 秒为过期。DSH 主动检查最多等待 2.5 秒，要求检查开始之后且比基线更新的心跳；缓存仍新鲜但未推进时仍报告超时。独立判断插件、绑定父会话和路由配置/模型退避，不用模型请求检验账号。

Codex 增加两层证据：已绑定 MCP worker 每 0.5 秒发布独立连接心跳，显示连接空闲/桥接调用中及最近活动；原生执行状态只读当前项目已登记 session ID 对应的 Codex 线程索引和 task_started/task_complete/turn_aborted/item_completed 事件。使用 turn_id 区分轮次，旧轮次迟到的完成事件不会结束新轮次。最近轮次已完成显示空闲，中止显示已中止；轮次开始且 120 秒内有同轮运行事件显示执行中，缺失或过期显示状态待确认。MCP 在线不等于模型正在执行；完成历史可被识别，但不单凭它点亮在线绿灯。其他 Harness 的原生执行状态暂不推测，MCP 连接心跳机制可共用。

原生 Codex 仅检查 `CODEX_HOME`（缺省用户 .codex）中当前版本可识别的 state_*.sqlite，使用 mode=ro 并匹配线程 ID、项目 cwd、rollout 元信息和目录边界；不批量读取所有对话。不复制正文、推理、凭据或模型输出，只返回执行状态和时间。会话文件尾部有界读取 8 MiB，未知格式/权限不足/未闭合且过期返回待确认。原生状态以本机安装格式为边界，不声明其他版本或远端宿主已验证。

- `GET /api/connections`：read/human 可读，plugin 拒绝；返回 checked_at、heartbeat_ttl_seconds、agents。`/api/state` 同时附带 connections。
- `POST /api/connections/probe`：仅 human token，浏览器 Origin 拒绝；`{}` 兼容 DSH，或传 `{ "target": "codex", "session_id": "可选的当前项目会话ID" }`。target 可为 dsh:desktop/codex/cursor/dsh/pi/workbuddy。返回快照及 probe：target、started_at、finished_at、confirmed、outcome（heartbeat_advanced/native_state_read/timeout/unavailable）、route_ready、method（observe_new_heartbeat/observe_controller_heartbeat/codex_native_events）、model_request_sent=false。Codex 原生执行状态可读时主动读取，否则等待已接入的 MCP 新心跳；不把仅识别会话但状态未知算作运行验证成功。主动等待不持有面板观察锁。
- 快照仅复制明确的身份/目录/状态字段，不输出令牌或任意原生消息；最多读取 1 MiB 心跳，最多列出 200 个原生会话，历史任务最多 500 个、各最近 20 次尝试。原有派发/审批/账本状态机不变。

原“运行与配置”内容保留在同页第二个标签。实现入口为 `conductor/connections.py`、`controller_presence.py`、`codex_status.py`、`mcp_server.py` 及 `desktop/qt/connectionview.{h,cpp}`；MCP 每个实例使用独立文件，正常断开发布离线，worker 崩溃后心跳过期，旧实例关闭不会覆盖新实例。旧 MCP worker 需重启后才发布新心跳；不要求改宿主配置。最新验证统一见 [TESTING.md](TESTING.md)。

## 实现与维护

- `conductor/workbench.py` 从同一账本生成只读展示投影；`/api/state` 保留原 graph，并增加 workbench。没有新增派发、审批或验收状态机。
- `desktop/qt/workbench.{h,cpp}` 负责 Agent 树、窗格、关系图和摘要；`main.cpp` 保留服务连接与审批页面。
- `desktop/qt/windowchrome.{h,cpp}` 负责无标题栏窗口、贴角按钮与 Windows 命中测试；应用名称仍作为任务切换和辅助功能元数据保留，页面不再绘制系统应用标题。
- `desktop/qt/theme.h` 集中管理灰阶与语义颜色，按 [Ant Design 暗色/紧凑主题与 Design Token](https://ant.design/docs/react/customize-theme/) 映射到 Qt 原生控件。背景为 #141414，容器 #1b1b1b，卡片 #1f1f1f，选中 #303030；选择、圆角侧栏和留白根据用户参考图调整。状态颜色只用于小范围提示，验收进度与流程阶段使用灰度层级。
- 导航使用 [Ant Design Icons 官方 outlined SVG](https://github.com/ant-design/ant-design-icons/tree/master/packages/icons-svg/svg/outlined)，资源与 MIT 许可证保存在 `desktop/qt/icons/`，由 Qt Svg 渲染。这里采用 Ant 的视觉与组件规范，不加载 React/antd 或浏览器内核；截图中的插画背景不用于任务数据区。
- 本轮应用用户指定的 `ui-ux-pro-max` 技能规则。其目录没有搜索脚本，因此使用已读取的可访问性、反馈与布局规则，未伪造或持久化数据库搜索结果。目标是 Windows 桌面，手机安全区等规则不适用；没有引入动画、浏览器或 React 运行时。

构建和启动见 [desktop/README.md](../desktop/README.md)，唯一测试索引见 [TESTING.md](TESTING.md)。
