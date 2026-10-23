# Conductor DSH Desktop 插件

该可选 Cordis 插件运行在用户已有的 DSH Desktop profile 中。它通过 `<project>/.conductor/dsh/` 接收已持久化的本机任务，创建挂载 standard preset 的原生子会话，并保留父聊天。不会安装替代 DSH CLI，不会修改全局模型账号。

插件目前以本机已安装 DSH 0.2.0-rc.2 家族的 `agents.create / agentPresets.mount / followup / whenIdle` 契约为实现依据。语法/队列契约检查不是你的 Desktop 实机验收；安装前应保留 profile 并确认 API 版本。

使用离线安装器，先查看实际路径，再执行同一命令加 `--apply`：

```powershell
node scripts/install-dsh-plugin.mjs '--profile=你的 Desktop profile 绝对路径' '--project=项目绝对路径'
```

安装器保留清单和 profile patch 的备份，只添加自己的 bundle、离线发布副本及配置覆盖块，不安装依赖、不重启 Desktop。已有安装会拒绝覆盖，升级前先核对自己的版本与活动任务。支持 HMR 的 profile 会自动加载；否则需要在没有活动任务时由用户重新打开 Desktop。项目路径放在 profile override 中，避免重新安装插件丢失绑定。一次只能由一个 profile 消费同一项目队列。插件卸载/停止会取消并等待自己的活动子任务，不结束原父会话。

在项目 `.conductor/config.toml` 配置：

```toml
default_executor = "dsh:desktop"
dsh_session_id = "实际存在的原生父会话 ID"
dsh_provider = "实际使用的 provider ID"
dsh_model = "明确选定的 model ID"
workspace_mode = "worktree"
single_active_worker = false
max_active_workers = 4
herdr_pane = ""
```

启动插件后，`conductor_describe` 会报告 DSH 的原生会话与就绪情况。未连接、父会话不匹配、模型未配置时拒绝派发，不静默换引擎。原生审批仍在 DSH 中处理，执行器不挂载主控 Conductor MCP。

队列协议：`<attempt>.request.json` 原子发布；插件认领为 `.running.json`，状态写入 `.state.json`，取消用 `.cancel`。请求和状态均绑定 attempt_id；重复请求不重放。插件或机器崩溃后的 `.running.json` 保留，不能删除后冒充全新任务。`owner.lock` 遗留时先确认原 profile/进程已结束，再由用户处理该项目自己的锁，插件不自动夺取活跃队列。

交付仍由任务写入指定的 delivery_path；原生 turn 完成、模型归属校验和 handle 清理完成后才发布 completed。任何无法确认排空的状态保持 unknown，主控不会释放写槽或自动重复执行。

审批通过原生 `session/event` 中的 approval/asked、approval/decided 跟踪，主控和面板可看到阻塞、原生子会话 ID、请求 ID、工具及原因。不会自动批准，也不更改 ask/never 策略。当前 Desktop 不保证把独立 worktree 子会话的审批显示在原父聊天中；若无法在 DSH 中定位处理，应取消原尝试，不能删除队列重派或直接关闭沙箱。

2026-10-23 实机发现的 Windows ACL 问题已在桥接自有 worktree 的准备阶段修正：先保存原访问控制描述，仅给现有所有者补齐可继承的 WRITE_OWNER，以满足原生沙箱设置完整性标签的需要，不关闭沙箱，不改变主项目 ACL。原生文件任务、默认沙箱 PowerShell 任务、真实取消、两个 DSH 子任务并行及下游依赖集成均已独立验收，详见项目测试说明。
