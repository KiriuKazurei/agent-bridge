# 原生会话发现、选择桥接与会话迁移

更新：2026-10-27。开发前快照：本地提交 `dd53c9e`。当前支持原生 Codex / DSH 会话发现、桌面选择桥接和 Codex → DSH 原生历史导入；保留原离线转换器。不会因导入或桥接发送模型请求。原生格式/持久化验证与当前正在运行的 DSH 插件是否已重载分开报告，最新结论见 [TESTING.md](TESTING.md)。

## 1. 用户目标与交付级别

目标流程是：选择来源会话 → 选择目标 Harness/项目/模型 → 兼容检查 → 阅读转换预览与损失报告 → 新建目标会话 → 继续工作。优先研究 Codex → DSH、Claude Code → Codex，随后复用格式适配器扩展。

必须区分：

| 级别 | 含义 | 当前状态 |
|---|---|---|
| 只读识别 | 判断格式、版本、会话/分支、消息与不支持项 | 已有初版；仅支持下表明确范围 |
| 上下文交接 | 转为统一记录与可读交接材料，让目标在新会话理解背景 | 已有离线导出；需要人工检查与自行交给目标 |
| 原生历史导入 | 目标会话将旧历史作为自己的历史展示并恢复 | Codex → DSH 已实现；user/assistant 保留角色，工具降为历史文字；原生 V4 reader 与持久化回读已验证 |
| 原生继续执行 | 目标按正确工作区、工具、模型、权限继续新一轮 | 导入后可在 DSH 选择新会话，或在 Conductor 选择它作为执行父会话；新模型轮次仍需用户发起，未做模型质量验收 |

不能用一段摘要或一个能解析的 JSON 文件宣称“原生迁移完成”。不迁移运行中的进程、沙箱授权、未完成审批、账号凭据、MCP 连接或模型私有推理状态。会话历史不包含文件系统快照，代码与未提交改动必须另行核对。

## 2. 已调查的来源与证据

| Harness | 来源格式 / 恢复入口 | 当前解析范围 | 已知边界 |
|---|---|---|---|
| Codex | 本机 `codex-cli 0.149.1`；JSONL 外层 timestamp/type/payload，现场还有 ordinal。官方 app-server 有 thread/read、resume、fork | session_meta、response_item 中的文本、函数/自定义工具调用及结果；忽略 event_msg 的重复 UI 投影 | 分页存储、compacted/replacement_history、world_state、fork lineage 不等于简单消息数组；当前包仅作归档交接 |
| Claude Code | 官方 Agent SDK 文档明确默认 transcript 在 `~/.claude/projects/`，并支持按 session ID resume、fork 与外部 SessionStore | 常见 user/assistant JSONL；sessionId、uuid、parentUuid；文本、tool_use/tool_result；显式分支选择 | 本机没有发现默认目录中的真实 transcript，也没有找到 claude CLI；解析范围仅有人工构造合同样本，未作真实 Claude 恢复验收 |
| DSH | 本机源码的 SESSION_FORMAT_VERSION=4；版本化 JSONL generation；默认物理压缩 zstd；原生 Session store/persistence/format catalog | V4 UTF-8 明文事件的消息投影，连续 seq、surfaceOp append/replace；保留替换前的消息归档 | 不支持直接读取 zstd、旧 V0–V3、packed 历史或全部原生 invariant；必须交给 DSH 原生格式目录解码/升级 |

本机 Codex 格式调查只读取本项目已有会话前 1001 条记录的**类型和键结构**；没有把真实对话、工具结果、账号信息或私有推理复制为测试 fixture。

从当前安装版生成的 app-server JSON Schema 中，`ThreadResumeParams` 的 required 为 threadId，没有 history/path 等外部历史导入参数；`ThreadStartParams` 也未提供任意外部消息数组。故本轮不伪造本地 rollout、SQLite 索引或一个未提供的 API 来冒充支持 Claude → Codex 原生导入。该结论限定于本次检查的版本，不代表所有未来版本永远不支持。

研究产物位于忽略的 `.run-data/research/sessions/codex-0.149.1/`，由 `codex app-server generate-json-schema` 本地生成，不发起推理。当前 CLI 在受限环境打印的 arg0/PATH 临时目录权限警告没有被当成会话损坏或模型错误。

### 权威资料

- [Codex app-server 官方文档](https://learn.chatgpt.com/docs/app-server)：原生 thread 的读取、恢复与派生。
- [Codex CLI 官方文档](https://learn.chatgpt.com/docs/codex/cli)：保存会话的继续入口。
- [Claude Agent SDK sessions](https://code.claude.com/docs/en/agent-sdk/sessions)：continue/resume/fork 与会话/文件系统的边界。
- [Claude SessionStore](https://code.claude.com/docs/en/agent-sdk/session-storage)：JSONL 默认位置与按原顺序保存的 opaque entry；不能将其当成承诺任意外部消息可被无损导入。
- DSH 源码根：`D:/Datas/Programs/PGFile/DeepseekStudio/dsh-0.2.0-rc2/`。核对 `packages/core/session/src/types.ts`、`packages/session/session-format-catalog/src/generated.ts`、`session-format-v1-to-v2/src/codec.ts`、`session-format-v3-to-v4/src/codec.ts` 与 `session-persistence-jsonl/README.zh.md`。目录名不代表实际当前格式版本。

## 3. 当前转换器与命令

维护入口：[conductor/session_transfer.py](../conductor/session_transfer.py)。纯 Python 标准库，不启动原生 Harness、不访问 provider、不自动发现或扫描所有聊天。

```powershell
# 只读检查；stdout 只输出元数据和警告，不打印对话正文
.\.venv\Scripts\python.exe -m conductor.session_transfer inspect '明确选择的会话.jsonl' --target dsh

# 导出到不存在的新目录；不会覆盖已有交接包
.\.venv\Scripts\python.exe -m conductor.session_transfer export '明确选择的会话.jsonl' --target codex --output '.run-data/session-transfers/example'

# Claude 分支不唯一时先明确选择叶消息，不能把多条分支交错合并
.\.venv\Scripts\python.exe -m conductor.session_transfer inspect 'Claude会话.jsonl' --harness claude --leaf-id '目标消息uuid' --target codex
```

target 为 codex/dsh/claude，目前只影响目标标识和报告，不表示输出已成为该 Harness 的原生存储格式。输出包括：

- `bundle.json`：统一消息投影、归档、源校验值和警告。
- `handoff.md`：按原顺序列出的可读历史参考，包含工具名称/关联 ID。可以人工交给目标；不是可自动执行的脚本。
- `report.json`：转换限制与结果，固定 `mode=context_handoff`、`native_resume_verified=false`、`automatic_execution=false`、`requires_content_review=true`。

默认正文上限 64000 字符；超限会显式报告 handoff_truncated，bundle 仍保留该转换器能够提取的全部消息。`--max-chars` 可调整，不会悄悄用模型总结。源文件上限 64 MiB，坏行或撕裂尾部明确拒绝，不自动修复原文件；压缩 DSH 日志报 compressed_dsh_requires_native_export。

内置凭据模式替换覆盖常见 Bearer/API key/token/password 形态，**只是启发式处理，不能保证识别任意私有数据或自定义密钥**。包与正文可能包含代码、项目路径和敏感对话，必须本地检查，不应自动上传。未保留私有/加密 reasoning，也不把源 system/developer 消息升级为目标策略。

### 原生桌面接口

Qt 继续通过现有 Rust 私有连接调用同一 Python 核心，新接口仅接受桌面 human token；read/plugin token 均拒绝。浏览器 Origin 写入仍拒绝，不向 MCP 或插件暴露任意本地文件读取入口。

- `POST /api/session-transfers/inspect`：source_path（人工明确选择的绝对路径）、target，选填 harness/leaf_id；返回 report 与有界消息预览，最多 40 条，每条最多 4000 字符，超限明确标记。
- `POST /api/session-transfers/export`：同上，另需 expected_sha256 和 request_id；重新只读解析并核对预览指纹，源改变返回 source_changed。仅写入当前项目 `.conductor/session-transfers/<request_id>/`；同 ID 同源/目标返回原结果，不覆盖其他导出。
- 返回报告继续固定 context_handoff/native_resume_verified=false/automatic_execution=false。Qt 可复制 handoff 或由用户点击打开自有输出目录；不会将生成包直接写进 Codex、Claude 或 DSH 会话库。

以上接口已加入现有 test_panel 和原生 GUI smoke，合成来源与项目均隔离验证。变更目标或分支会使预览失效，须重新检查后才能导出；界面请求期间锁定相关输入。

## 4. 中间格式 v1

这是当前转换器的离线归一化合同，与 [Agent TaskEnvelope/Delivery](AGENT_PROTOCOL.md) 独立，不给既有任务消息增加字段。

```json
{
  "version": 1,
  "source": {
    "harness": "codex",
    "session_id": "source-id",
    "cwd": "E:/project",
    "format_version": "0.149.1",
    "sha256": "SOURCE_BYTES_SHA256"
  },
  "messages": [{
    "id": "record-2-0",
    "role": "user",
    "original_role": "user",
    "text": "用户要求与历史讨论",
    "source_record": 2,
    "block": 0
  }],
  "archive": [],
  "warnings": [{"code": "context_only", "message": "尚未验证目标原生恢复"}],
  "redactions": 0
}
```

role 为 user/assistant/reference/tool_call/tool_result。工具保留 name/call_id 和历史文本，不在转换时映射为可执行工具。source_record 是原始 JSONL 的零起始行记录坐标；DSH 节点另记 source_seq。Claude source 另记选定 leaf_id。archive 保留已提取的归档记录，**不是原始文件的无损副本**。

Codex 的 event_msg 与 response_item 不能同时当成两次对话；只消费后者。遇到 compaction 给出原生 reader 必需的警告，不宣称归档顺序等于当前模型有效上下文。Claude 按 parentUuid 回溯指定分支，缺父节点、循环、多 session、重复 UUID 均拒绝。DSH 对可理解的 surface replacement 更新消息投影，归档保留被覆盖记录；未知必需事件或不支持的替换拒绝，不静默跳过。

## 5. 原生发现与 DSH 导入实现

### Magpie 参考与边界

已阅读 [dsh.go](https://github.com/yetone/magpie/blob/main/internal/sessions/dsh.go)、[codex_discovery.go](https://github.com/yetone/magpie/blob/main/internal/sessions/codex_discovery.go)、Windows 文件标识补充、[carry.go](https://github.com/yetone/magpie/blob/main/internal/sessions/carry.go) 和 [carry_convert.go](https://github.com/yetone/magpie/blob/main/internal/sessions/carry_convert.go)。参考原生目录发现、最新 generation、变化缓存、源只读、新建目标及源快照复用机制。上游当前转换表是 Codex ↔ Claude，没有 Codex → DSH writer；本项目自行接通 DSH 原生 API。[来源及 MIT 声明](../third_party/magpie/README.md)。

`conductor/native_sessions.py` 从 CODEX_HOME / DSH_HOME（默认用户主目录下 `.codex` / `.dsh`）读取会话，不依赖 Conductor 的历史登记。Codex 优先只读 SQLite threads；索引不可用时从 rollout header 发现，状态从白名单生命周期事件读取。首次最多读取 8 MiB 尾部，后续按已读位置和文件指纹增量追踪；缺少起始事件或证据过期显示 unknown。DSH 只取每个目录最新逻辑 generation，再以修改时间选相同代次；Python 3.14 标准库可读取 zstd header。列表不输出对话正文，默认仅当前项目，迁移来源可主动勾选其他项目。

连接页合并原生发现与当前插件/MCP 观测，原生会话存在不等于 MCP 在线。已登记 Codex 的即时项目校验优先于列表缓存，防止跨项目或旧缓存反向抬升状态。DSH 在线执行状态来自每个 Agent 自己的 status/审批，而非项目中其他任务。

### 目标适配器合同

每个 Harness 应提供 discover → export_snapshot → validate_import → create_imported_session → open/resume 五种明确能力；不能只用一个 supports_migration 布尔值掩盖差别。

- discover 读取 native metadata，只返回用户选定项目内的候选；与插件 profile/session 归属一致。
- export_snapshot 返回稳定切点、源 revision/hash、native schema 版本、分支与附件清单。活跃源可以做经验证的 fork/snapshot，但不能把未决工具调用当成已完成。
- validate_import 返回逐项 preserve/transform/reference_only/omit/unsupported，包含工具配对、附件、compaction、上下文预算、目标模型与工作区差异。
- create_imported_session 只创建新目标会话，不覆盖源会话、不迁移执行权或审批。以 migration_id + 源 hash + 目标配置 revision 幂等，结果未知先查询不重建。
- open/resume 必须拿到真实目标 native_session_id 与原生读取回执后启用；发起新模型轮次是另一项用户动作。

### Codex → DSH

桌面先复用原转换器预览并锁定源 SHA-256，再向项目 `.conductor/dsh/session-operations/` 发布独立操作。插件 `src/native-sessions.js` 使用 `ctx.agents.create/resume`、standard preset 和当前项目 cwd；逐条建立闭合的 V4 turn/step，保留 user/assistant，工具转换为 assistant 历史文字，来源 system/developer 转为 recall 参考。不会拼接压缩文件或迁移执行权。源指纹写入 ignorable provenance record，同一源快照/目标项目复用目标 ID；已存在目标通过原生 stat/resume 恢复，不再次创建。

只有原生 flush 成功、独立 persistence reader 回读与 Session 投影一致、消息数及源指纹匹配，才返回 completed。中断操作保留 running/unknown，恢复原目标，不重放创建或发送 prompt。隐藏推理、附件和供应商 replayState 不迁移；compaction 的精确有效上下文、目标上下文预算及用户实际续聊质量仍有边界，不宣称无损搬运整个运行时。

### 桌面 API

原桌面 human token / Origin 拒绝规则沿用。GET 列表不包含正文；下列 POST 仅桌面 human 可调用，plugin/read token 均拒绝。

| 接口 | 行为 |
|---|---|
| `GET /api/sessions[?scope=all]` | 原生会话元数据、当前路由与配置 revision |
| `POST /api/sessions/bridge` | request_id、所选 Codex / DSH session_id、provider/model、expected_revision；发布恢复操作 |
| `POST /api/sessions/import` | source_path、预览 expected_sha256、request_id；发布 Codex 历史导入 |
| `POST /api/sessions/operation` | request_id；返回 queued/pending/completed/failed/unknown，以及原生 ID/回读证据 |

桥接必须是当前项目的可绑定根会话；原生回读成功后才改未来任务路由。后台观察器也会完成已经明确授权的桥接，关闭对话框不会遗弃操作。保存 `session-bridge.json`，新 DSH Desktop 派发验证所选 Codex 主控；既有冻结尝试不改。使用原有项目重载信号让 MCP 工作进程在调用边界刷新配置，不关闭 Codex 或重派任务。

当前插件在线却未声明 `native_sessions.v1` 时，提交立即报告需在 DSH 重载插件，不把旧进程的心跳当作新功能已就绪。

### Claude Code → Codex

优先寻找并验证目标 Codex 版本公开的导入/创建历史能力；若没有，先提供交接包+新 thread 的可理解上下文。任意写入 rollout/index/SQLite 的方案必须作为明确的版本锁定实验适配器，隔离 CODEX_HOME 后测试，不能直接试写用户的真实配置或会话目录。

工具名相似不代表工具语义、路径、输出或审批相同；Read/Bash 等先作为历史参考。历史 assistant 文本与来源 system/developer 指令分开，后者默认降为参考。模型隐藏推理、加密 blob、签名和提供方专属缓存不跨 Harness 复用。

## 6. UI 流程与接入边界

会话迁移仍是独立分页：顶部原生会话列表（或手动文件）、来源、目标和分支，中间全宽预览及损失报告，底部“生成交接包 / 导入到 DSH”。“连接与设置 → 选择会话桥接”提供两端原生会话及明确 provider/model。表单请求期间禁用输入，错误和未确认状态保持可见。

1. **来源**：选择 Harness、项目与会话；手动文件或原生导出二选一。多分支必须明确选择。
2. **检查**：显示可用能力、来源版本、源切点、当前/目标工作区、模型差异和不能迁移的项目。
3. **预览**：左右对照角色/消息与损失项，可展开工具历史和完整名称；默认不上传、不自动摘要。
4. **生成**：可导出离线包；Codex → DSH 还可创建目标原生历史。
5. **继续**：仅在持久化回读通过后显示目标会话 ID，用户可在 DSH 选择它，或回连接页桥接；不自动请求模型。

迁移不改变任务 owner_brain_id，不转移账本写权限；主控任务交接仍走现有 handoff。把一次迁移当成新任务或取消旧执行，都需要各自的明确动作。

## 7. 验证与剩余工作

测试责任归属：[tests/test_session_transfer.py](../tests/test_session_transfer.py)，使用项目原 pytest 入口。它长期负责跨 Harness 消息转换合同；没有为本次任务另建 runner。覆盖来源识别、工具配对、混合内容顺序、Claude 分支、DSH replacement/归档、未知结构、坏行、只读性、凭据模式替换、显式截断、输出拒绝覆盖及 CLI 不打印对话。

原离线转换器、原生目录/长轮次/项目隔离/幂等及桥接回执都纳入现有 test_session_transfer；权限/状态继续由 test_panel 负责。Node 模拟宿主与可选本机原生模块检查共用 desktop-plugin.test.mjs，未新建独立 suite/runner，未复制真实聊天为 fixture。最新结果、入口及产物见 [TESTING.md](TESTING.md)。

剩余边界：正在运行的旧插件必须重载；真实用户对话的人工续聊验收、Claude 现场样本、附件复制、DSH 压缩日志的完整反向导出、分支/compaction 精确恢复和目标上下文预算尚未验收。
