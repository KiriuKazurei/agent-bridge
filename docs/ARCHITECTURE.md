# Conductor 架构

主控通过 stdio MCP 维护需求、任务 DAG、派发和验收；Conductor 使用项目 SQLite 账本与原生执行器适配器；Herdr 负责 CLI 终端生命周期，DSH Desktop 由独立 Cordis 插件接入。

完整的分层、接口、执行策略和验收门禁见 [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)。测试入口与当前结论见 [TESTING.md](TESTING.md)。

DSH 单插件整合的目标职责、模型目录与选择、原生审批、MCP 生命周期及接口合同见 [DSH_PLUGIN_SPEC.md](DSH_PLUGIN_SPEC.md)。`bridge_control.py` 已实现由面板 HTTP 服务承载的控制面：运行信息与能力重新协商、在线实例定位、事件连续确认和管理命令持久化。事件拒绝不发布部分事实，命令能力检查复用协商结果；独立 headless 服务与真实宿主验收范围以 [TESTING.md](TESTING.md) 为准。

原生 Codex / DSH 会话发现、桌面选择桥接、Codex → DSH 原生历史导入及离线交接边界见 [SESSION_MIGRATION.md](SESSION_MIGRATION.md)。发现直接读取原生存储；创建/恢复经 DSH 插件的独立持久操作队列和原生 API，回读确认后才报告完成，不把它混入任务派发或转移原任务归属。整体布局审视和迁移入口的视觉探索见 [UI_UX_REVIEW.md](UI_UX_REVIEW.md)。

核心边界：

- 先建立持久化 attempt 和运行占位，再发送；未知结果不自动重放。
- 单任务交付通过独立文件关联 task/attempt，并等执行结束后收取。completed 不等于 accepted。
- Git 项目使用任务 worktree，非 Git 维持单写者；依赖结果进入下游基线。
- 验收由主控提交，核对实际证据和源码指纹；整改携带 findings。
- 取消确认执行结束后才释放运行槽；unknown 保留占位。
- 取消不等于依赖已验收。作废任务的旧硬边由主控经 dependencies_update 显式替换/撤销；仅允许从未派发的下游，事务内检查所有权、原执行排空、当前依赖集合与无环，保留软边和追加审计，不复活旧任务或重置预算。
- 面板、MCP 和 CLI 使用同一业务核心及账本；面板提供后台观察，不另建状态机。
- Rust / Qt Widgets 原生壳复用该核心，提供任务/需求/依赖/交付与审批页面。审批落同一 SQLite 表，按任务主控会话路由，桌面与父聊天共享单次决定；见 [APPROVAL_BRIDGE.md](APPROVAL_BRIDGE.md)。DSH 实际提权仍等待用户新增插件接入。
- 文件队列/SQLite 是同用户协作边界，不宣称 OS 沙箱。原生工具和审批仍由各 Harness 管理。
- 旧账本采用增量字段迁移，旧执行不自动重播；已有模型和启动配置不被脚本整份覆盖。
- stdio MCP 由轻量 supervisor 持有连接，业务工作进程可单独重启并恢复原项目/主控/访问权限。桌面重启专属观察后端，并通过项目重启信号通知已接入的 supervisor；不结束原生执行器。底部「一键重启」还会更新已注册宿主配置中的 Conductor 代次，让 Cursor 重新拉起 MCP 进程。runtime_tools/runtime_call 提供读取最新业务 schema 与调用的固定入口，避免宿主工具目录缓存阻碍新增接口；配置漂移仍遵循原安全守卫。
