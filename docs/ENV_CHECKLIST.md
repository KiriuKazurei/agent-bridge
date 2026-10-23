# Windows 环境核对清单

> 下列勾选保留为 0.1 原型阶段的机器记录。0.2.0 的真实验收以 [TESTING.md](TESTING.md) 和 [DSH Desktop 插件说明](../plugins/conductor-dsh/README.md) 为准：Desktop 已安装不能用 `PATH` 中是否存在 `dsh` 判断；不要求为桌面路径安装替代 CLI。未验证的旧勾选不能作为新版本实机通过证据。

这一份是人工验收清单。自动化测试默认使用假的 Herdr，不会要求本机已经安装 Herdr 或 DSH。要把真实工人跑起来，再逐项打勾。

## Herdr

- [x] 项目内已放置 Herdr stable `v0.9.5`：`third_party/herdr/current/herdr.exe`。`herdr --version` 输出 `herdr 0.9.5`。
- [x] `herdr server` 已能在本机跑起来，并建好工作区 `conductor` / 标签 `bridge` / 窗格 `shell` 与 `dsh`。
- [ ] 安装 DSH 后，在右窗格执行 `dsh headless`，确认 `herdr agent list` 能看到 `working` / `idle`。
- [ ] 启动 `herdr` 后，本机 session 在客户端关掉窗口后仍然活着。
- [ ] 创建一个 workspace，确认能看到 pane id。把该 id 写入目标项目 `.conductor/config.toml` 的 `herdr_pane`。
- [ ] `herdr agent list` 能在另一个终端返回，不需要 Conductor 参与。

Herdr 官方 Windows 支持 ConPTY、持久 session 和 agent 自报状态。`herdr-synapse` 只有 macOS/Linux，不要把它装进这条链路。

## DSH

- [ ] `dsh` 在同一个用户的 PATH 里，版本可以执行 `dsh --version` 或按客户端关于页确认。
- [ ] 选定一个 profile（建议先用 `headless`）。
- [ ] 安装状态回写插件之一：
  - `dsh plugin --profile headless add github:Lbryany/dsh-herdr`
  - 或 `dsh plugin --profile headless add github:wenhao4126/dsh-herdr`
- [ ] 在 Herdr pane 里启动这个 profile。Lbryany 插件在 Windows 上会走 named pipe；进程环境里应能看到 Herdr 注入的 `HERDR_ENV` 和 `HERDR_PANE_ID`。
- [ ] 让 DSH 处理一条消息时，另一个终端的 `herdr agent list` 出现 `working`，空闲后回到 `idle`。审批等待应显示 `blocked`。
- [ ] 确认 DSH profile **没有**加载 Conductor MCP。工人只接收任务信封。

如果 `herdr agent start --kind dsh` 拒绝这个 kind，把 Conductor 配置改成 `dsh_use_shell_launch = true`，让 pane 里的 shell 执行 `dsh headless`。状态仍靠 `dsh-herdr` 回写。

## 契约烟囱

- [ ] Codex 按 [CODEX_SETUP.md](CODEX_SETUP.md) 连上 MCP，`conductor_connect` 成功且结果里没有令牌字段。
- [ ] 建一个至少三项、带 `blocks` 边的计划。未完成上游时，下游 `dispatch` 被拒绝。
- [ ] DSH 按信封末尾的格式回写 `CONDUCTOR_DELIVERY` … `END_CONDUCTOR_DELIVERY`。
- [ ] `conductor_status` 先变成 `completed`，此时下游仍不是 `ready`。
- [ ] Codex 提交带证据的 `accept` 之后，下游才进入 `ready`。
- [ ] 故意 `reject` 一次，`rework` 一次，再次 `accept`。默认 `rework_limit` 是 1，第三次整改会被拒绝。
- [ ] 用同一个 `request_id` 再派发一次，不会多出一个 attempt。

## 明确不做

- 不在这台 Windows 机器上运行 Synapse。
- 不把 Pi、WorkBuddy 当作 MVP 的必装项。适配器已经注册，实机接入放到后续。
- 不把执行器自己的完成声明当成验收。
