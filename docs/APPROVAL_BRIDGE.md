# 审批桥接协议 v1

当前接收方为 **Codex 主控聊天，同时在桌面显示**。审批跟随任务账本的 `owner_brain_id` 绑定父聊天，响应返回 `parent.host/session_id/brain_id`，不写死 Codex。后续其他 Harness 注册同一主控接口后可接收；当前仅 DSH Desktop 提交端已定义。更换任务主控后，旧审批失效，不能把原有允许转移给新会话。

## 运行与权限

运行 `scripts/start-desktop.ps1`。Rust 启动自己拥有的 Python 服务，随机 loopback 端口，Qt 从同一核心读取任务/需求/依赖/交付。关闭窗口只关闭该服务，不取消 DSH 任务。

DSH 插件读取 `<project>/.conductor/approval-bridge.json`：

```json
{"version":1,"instance":"random","pid":123,"url":"http://127.0.0.1:PORT","token":"PLUGIN_TOKEN"}
```

所有请求使用 `Authorization: Bearer TOKEN`。POST 还需 `Content-Type: application/json`，最大 64 KiB。仅绑定本机地址；拒绝外部 Host 和带 Origin 的写入。插件令牌只能提交/查询/回执，不能批准。桌面人工令牌只通过进程私有启动管道交给 Qt，不写入发现文件、不通过 MCP 返回。浏览器旧面板仍只读。

这是同一用户下的应用协议，不是防止同用户进程或模型调用 shell 的 OS 安全边界。MCP 的 `user_reply` 是审计记录，不能密码学证明它来自用户；主控必须遵守下面的交互约束。原生 DSH 必须保持在线，且已发布匹配的 pending_approval_ids；动作 cwd 必须匹配该次工作区。离线或失效的请求不能复用历史允许。

## DSH 插件提交

先用 `GET /api/approval/context?native_session_id=原生子会话ID` 解析 `task_id/attempt_id/cwd/parent`，客户端对应 `client.context(nativeSessionId)`。无需插件直接读取业务 SQLite；找不到匹配的活跃尝试时不能猜测任务 ID。

`POST /api/approvals/request`，以下为完整字段，不能增加未知字段：

```json
{
  "version":1,
  "approval_id":"bridge-unique-uuid",
  "task_id":"TASK_ID",
  "attempt_id":"TASK_ID-a1",
  "native_session_id":"session-CHILD_UUID",
  "native_approval_id":"NATIVE_APPROVAL_UUID",
  "tool_name":"shell",
  "call_id":"TOOL_CALL_ID",
  "reason":"为什么需要这一次提权",
  "action":{
    "command":"完整原始命令",
    "cwd":"完整执行目录",
    "sandbox_permissions":"require_escalated"
  },
  "expires_at":1792700000
}
```

`expires_at` 是未来最多 900 秒的 Unix UTC 秒；示例值必须替换。`action` 应覆盖完整命令/工具参数、执行目录、请求的权限和目标范围，供用户检查，不执行其中的内容。ID 为 1–64 位字母数字与 `._-`。reason 不得为空；可选 callId 缺失时由插件生成稳定关联 ID。

任务和 attempt 必须属于本项目，当前执行器为 `dsh:desktop`，原生子会话必须与账本/原生执行插件已发布的状态匹配。如果子会话尚未发布，返回 `409 approval_binding`，保持原生请求等待后重试，不能换 attempt。主控接收方由账本解析，插件不能自报另一个父聊天。相同审批 ID 和完全相同 payload 幂等；任何动作、绑定、有效期变化均冲突。同一原生会话/原生审批不能换桥接 ID 再次提交。

响应包含原请求，以及 `fingerprint/status/parent/decision/native_ack`。后续必须使用服务器返回的动作指纹。`GET /api/approval?id=APPROVAL_ID` 查询当前状态；建议 400–1000ms 轮询，不重复提交新请求。

客户端：[approval-client.mjs](../plugins/conductor-dsh/approval-client.mjs)，仅使用 Node 原生 API：

```js
const client = await connectApprovalBridge(project);
const item = await client.submit(request, nativeSignal);
const outcome = await client.wait(item, nativeSignal);
// 从原生 approval/request answerer 返回 outcome，让 DSH 原生服务处理权限。
// 在匹配的原生 approval/decided 事件已经持久化后：
await client.acknowledge(item, outcome);
```

## DSH 原生接入点

当前安装版 DSH 使用 `approval/request` waterfall，参数包含 agent/toolName/callId/reason/signal。原生服务先写 `approval/asked`，再调用 answerer，最后写 `approval/decided`。`approval/asked` 的 ID 不在 answerer 参数里，插件需要按 agent.session 与 callId 关联；缺少稳定关联时不得猜测。原生审计通过 `session/event(session,event)` 观察。

插件必须保存原请求和 signal，返回 `allowed-once/rejected/cancelled/unavailable` 中的一种。只有 `allowed-once` 放行当前动作；不调用 setPolicy，不关闭沙箱，不授予持续权限，不向空闲父 Agent 注入会自动触发模型执行的提示词。

同一请求只能有一个实际 answerer。需要明确 waterfall 顺序及回退逻辑，防止本地审批和桥接并行处理。桥接不可达、进程重启、超时或关联不明时返回 unavailable/cancelled，绝不重放此前的允许。原生 signal 取消后丢弃任何迟到的允许。

原生决定已持久化后调用 `POST /api/approvals/ack`：

```json
{"approval_id":"bridge-unique-uuid","fingerprint":"SERVER_SHA256","outcome":"allowed-once"}
```

原生回执允许四种 outcome。桥接不会根据桌面按钮模拟原生成功。若原生执行已结束或已过期而无法回执，保留现场供主控检查，不通过重派恢复。

## 主控聊天与桌面决定

`conductor_wait` 遇到本聊天所属 pending 审批立即返回 `attention_required=true` 和请求内容，不取消、不重派。`conductor_approval_inbox` 可单独读取；仅返回绑定本主控的审批。当前 stdio 连接使用拉取，不宣称能唤醒空闲聊天或弹出 Codex 原生系统提权卡。

主控必须向用户展示完整 action/原因/目录并等待明确允许或拒绝。不能从“执行任务”推断“允许提权”，不能自行填写用户回复。拿到明确回复后调用：

```json
{
  "approval_id":"bridge-unique-uuid",
  "fingerprint":"SERVER_SHA256",
  "outcome":"allowed-once",
  "user_reply":"用户本次明确回复的原文"
}
```

工具名 `conductor_approval_decide`，另一 outcome 为 `rejected`。这是新工具，需要重载 MCP 才会出现。父聊天主控与桌面共享 SQLite 事务；一个入口决定后，另一个不能改写。重复相同决定幂等。

桌面先显示完整请求，再二次确认本次动作，通过私有人工令牌调用 `POST /api/approvals/decide`，body 与 ack 相同。插件令牌调用此接口会被拒绝。

状态为 pending → decided → resolved。decided 仅表示用户选择已记录；resolved 表示插件报告已收到匹配原生审计。expired/cancelled 不再接受允许。账本保存动作指纹、接收方、决定来源/时间和原生回执；不会在服务重启后重新发送工具命令。
