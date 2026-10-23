# Conductor 0.2：优化方案与交付门禁

主入口为现有 Codex 聊天；DSH 保留 Desktop 原生会话，Pi 等 CLI 经 Herdr 执行。独立工作台后续可复用同一核心。第一期包含本地任务观察面板。Windows 本机优先，暂不扩展跨机器和其他未验证 Harness。

## 底层框架

- 保留 Python 标准库、项目 SQLite/WAL 和 Herdr stable，不 fork Herdr，不引入云端服务或另一个 Agent loop。
- 每次派发先以事务预留槽位并建立 attempt，再准备工作区、记录执行身份及 sending 意图，最后发送。结果未知保留原尝试，不自动重发；`conductor_reconcile` 只恢复观察或确认派发前中断。
- 状态为 pending → ready → dispatched → running/blocked → completed → in_review → accepted/rework。执行失败进入 failed；取消经过 cancelling，确认执行已结束才成为 cancelled。completed 始终不等于 accepted。
- 旧数据库只增加字段，保留历史数据；旧 attempt 没有新运行身份时不采信旧终端文本，需人工核对，不能自动重放。

## 功能模块

- CLI 使用 Herdr 的实际 JSON 契约和独立 Agent 名称/窗格；DSH Desktop 使用独立 Cordis 插件与同用户文件队列，不启动替代 DSH CLI。
- 每个写任务使用独立 worktree；只有真正的项目 Git 根目录才启用。非 Git 项目或 shared 模式维持单写者。已有显式 single_active_worker 配置继续有效；并行要显式改为 false。
- Windows 原生 DSH 的自有 worktree 在派发前保存原 DACL 描述，只向现有目录所有者补齐可继承的 WRITE_OWNER，供 DSH 设置沙箱完整性标签。不会授予 FullControl、修改主项目权限或关闭沙箱；共享目录不自动修改权限。重定向到项目外的 worktree 路径拒绝创建。
- 工作区以已提交 HEAD 为基线，保留原目录未提交工作，不把未提交修改静默复制给执行器。主控审查通过后只在桥接自己创建的任务分支记录结果提交；不合并、推送或清理用户分支。
- 下游 worktree 合入已验收上游的结果提交；冲突在派发前报告失败并保留现场。整改先保存自己上次工作区的检查点，再把 findings 传入新的 attempt。
- 原执行已确认结束但交付缺失或无效时，允许在次数限制内显式整改，并传递失败原因；审批中、运行中和结果未知的尝试仍禁止重派。Git 仓库的属性与 Windows 换行策略继续生效，文本校验需区分提交 blob、检出文本和要求严格字节的最终产物。
- 执行器把带 task_id/attempt_id 的 UTF-8 JSON 写入本次工作区内的 `.conductor/artifacts/<attempt>/delivery.json`，可用时采用临时文件替换。主控等原生执行结束后采集并完整校验该文件，终端内容只用于诊断。
- 审查绑定源码指纹；证据引用实际非空日志/差异并记录哈希和尝试归属。阻断发现和审查后源码漂移拒绝 accept。模型判断需求是否满足，桥接层验证证据与状态，不声称一个日志就证明全部需求。

## 对应接口

- 既有 MCP 工具保留；数组全部声明对象 items。新增 `conductor_wait(task_ids, timeout_seconds=30)`，上限 50 秒；超时只结束观察，不取消或重新派发。
- 新增 `conductor_reconcile(task_id)`，恢复原 attempt 的观察。unknown 不能通过换 request_id 绕过，需核对原运行或取消排空后做明确整改。
- `conductor_describe` 区分注册与实际可连接状态。WorkBuddy/Intercom 未验证的执行路径显示未就绪；ACP 没有 runner 时明确拒绝。
- DSH Desktop 插件配置项目目录；Conductor 显式指定 native parent session/provider/model。插件建立原生子会话并挂载 standard preset，保留宿主工具和审批，校验实际模型。文件队列是同用户协作边界，不是 OS 沙箱。
- handoff 转移当前所有权，原 owner 不再具有写权限；计划修订与依赖修改同样检查所有权。未派发 ready 任务可修订，已执行范围冻结。

## 显示界面

- loopback 观察面板展示任务、依赖、执行端就绪、交付、尝试及审查记录；错误显示为错误，不能显示成空任务。
- 面板启动本地后台观察线程，读取同一账本并跟踪原运行。MCP 客户端关闭后，已经启动的原生执行器继续运行；面板存活时可继续收取结果。
- 原生审批等待必须显示 blocked，并展示子会话 ID、审批请求 ID、工具与原因。多个待审请求全部决定后才恢复 running；不代理自动批准。当前 DSH 对 worktree 子会话审批在父聊天的展示仍有限制，无法定位时走取消排空，不能默默无限等待。
- 首版通过 Codex 当前回合中的有界等待继续验收；结束原聊天回合后的自动唤醒不是首版保证。用户恢复聊天后，先读取原账本，不能新建任务冒充续接。

## 验收顺序

1. 离线契约与故障回归：示例回显、旧结果、部分输出、并发占位、送达后超时、取消排空、计划权限、真实文件证据、源码漂移。
2. 真实 Git worktree：两个写任务隔离、上游结果进入下游、用户原目录和 HEAD 保持不变。
3. 本地 HTTP：鉴权、项目状态、任务详情、Host 校验；面板页面另做浏览器检查。
4. 真实 Harness：安装 DSH 插件后确认父会话/模型，执行可逆小任务；Pi 接通后做双执行端并行与整改。不得用模拟或语法检查替代实机通过。
5. 最终产品验收：主控独立审查每项交付，核对集成结果与实际用户界面。当前结果与未验收项统一记录在 [TESTING.md](TESTING.md)。
