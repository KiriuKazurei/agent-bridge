# Conductor 架构

主控通过 stdio MCP 维护需求、任务 DAG、派发和验收；Conductor 使用项目 SQLite 账本与原生执行器适配器；Herdr 负责 CLI 终端生命周期，DSH Desktop 由独立 Cordis 插件接入。

完整的分层、接口、执行策略和验收门禁见 [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)。测试入口与当前结论见 [TESTING.md](TESTING.md)。

核心边界：

- 先建立持久化 attempt 和运行占位，再发送；未知结果不自动重放。
- 单任务交付通过独立文件关联 task/attempt，并等执行结束后收取。completed 不等于 accepted。
- Git 项目使用任务 worktree，非 Git 维持单写者；依赖结果进入下游基线。
- 验收由主控提交，核对实际证据和源码指纹；整改携带 findings。
- 取消确认执行结束后才释放运行槽；unknown 保留占位。
- 面板、MCP 和 CLI 使用同一业务核心及账本；面板提供后台观察，不另建状态机。
- Rust / Qt Widgets 原生壳复用该核心，提供任务/需求/依赖/交付与审批页面。审批落同一 SQLite 表，按任务主控会话路由，桌面与父聊天共享单次决定；见 [APPROVAL_BRIDGE.md](APPROVAL_BRIDGE.md)。DSH 实际提权仍等待用户新增插件接入。
- 文件队列/SQLite 是同用户协作边界，不宣称 OS 沙箱。原生工具和审批仍由各 Harness 管理。
- 旧账本采用增量字段迁移，旧执行不自动重播；已有模型和启动配置不被脚本整份覆盖。
