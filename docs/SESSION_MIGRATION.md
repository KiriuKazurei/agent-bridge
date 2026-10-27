# 跨 Harness 会话迁移：格式调查与转换器基础

日期：2026-10-26。开发基线：`365b40a` 之后的工作区。当前交付是**离线转换器基础**，不是已实现原生续聊的声明；没有写入用户原生会话目录或调用模型。

## 1. 用户目标与交付级别

目标流程是：选择来源会话 → 选择目标 Harness/项目/模型 → 兼容检查 → 阅读转换预览与损失报告 → 新建目标会话 → 继续工作。优先研究 Codex → DSH、Claude Code → Codex，随后复用格式适配器扩展。

必须区分：

| 级别 | 含义 | 当前状态 |
|---|---|---|
| 只读识别 | 判断格式、版本、会话/分支、消息与不支持项 | 已有初版；仅支持下表明确范围 |
| 上下文交接 | 转为统一记录与可读交接材料，让目标在新会话理解背景 | 已有离线导出；需要人工检查与自行交给目标 |
| 原生历史导入 | 目标会话将旧 user/assistant/tool 历史作为自己的历史展示并恢复 | 尚未实现与验证 |
| 原生继续执行 | 目标按正确工作区、工具、模型、权限继续新一轮 | 尚未联调；绝不因为导入自动启动 |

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

## 5. 后续原生导入设计

### 目标适配器合同（尚未实现）

每个 Harness 应提供 discover → export_snapshot → validate_import → create_imported_session → open/resume 五种明确能力；不能只用一个 supports_migration 布尔值掩盖差别。

- discover 读取 native metadata，只返回用户选定项目内的候选；与插件 profile/session 归属一致。
- export_snapshot 返回稳定切点、源 revision/hash、native schema 版本、分支与附件清单。活跃源可以做经验证的 fork/snapshot，但不能把未决工具调用当成已完成。
- validate_import 返回逐项 preserve/transform/reference_only/omit/unsupported，包含工具配对、附件、compaction、上下文预算、目标模型与工作区差异。
- create_imported_session 只创建新目标会话，不覆盖源会话、不迁移执行权或审批。以 migration_id + 源 hash + 目标配置 revision 幂等，结果未知先查询不重建。
- open/resume 必须拿到真实目标 native_session_id 与原生读取回执后启用；发起新模型轮次是另一项用户动作。

### Codex → DSH

优先由单一 DSH 集成插件接收经过确认的归一化资料，使用目标安装版 Session/Agent API 创建会话，并挂载用户选定的 preset、cwd 和模型。不直接手拼压缩 generation。若目标只能把交接材料作为一条新 user message 接入，产品必须标为“上下文接力”，不能显示“完整历史已迁移”。

完整历史导入还需处理 turn/step 闭合、sourceEventSeqs、surfaceOp、tool call/result、原生 source identity 与 V4 invariant。应先通过 DSH 自己的恢复验证，再测试不发模型的会话打开/历史回读，最后在受控项目里验证用户手动续聊。

### Claude Code → Codex

优先寻找并验证目标 Codex 版本公开的导入/创建历史能力；若没有，先提供交接包+新 thread 的可理解上下文。任意写入 rollout/index/SQLite 的方案必须作为明确的版本锁定实验适配器，隔离 CODEX_HOME 后测试，不能直接试写用户的真实配置或会话目录。

工具名相似不代表工具语义、路径、输出或审批相同；Read/Bash 等先作为历史参考。历史 assistant 文本与来源 system/developer 指令分开，后者默认降为参考。模型隐藏推理、加密 blob、签名和提供方专属缓存不跨 Harness 复用。

## 6. UI 流程与接入边界

会话迁移作为左侧导航的独立分页，不塞进原任务 dispatch 或模型配置，也不放在右侧栏。沿用现有原生 Rust/Qt 框架与灰阶 Ant Design 风格；布局候选见 [UI/UX 审视](UI_UX_REVIEW.md)。顶部选择文件、来源、目标和分支并检查；中间全宽标签提供只读消息预览与兼容性/损失说明；底部固定导出及产物动作。不会显示“恢复成功”或自动启动目标会话。

1. **来源**：选择 Harness、项目与会话；手动文件或原生导出二选一。多分支必须明确选择。
2. **检查**：显示可用能力、来源版本、源切点、当前/目标工作区、模型差异和不能迁移的项目。
3. **预览**：左右对照角色/消息与损失项，可展开工具历史和完整名称；默认不上传、不自动摘要。
4. **生成**：当前版本导出离线包；原生 writer 通过验证前不显示“在目标继续”。
5. **继续**：未来需拿到真实目标会话、打开回执和绑定一致性，再明确向用户提供该动作。

迁移不改变任务 owner_brain_id，不转移账本写权限；主控任务交接仍走现有 handoff。把一次迁移当成新任务或取消旧执行，都需要各自的明确动作。

## 7. 验证与剩余工作

测试责任归属：[tests/test_session_transfer.py](../tests/test_session_transfer.py)，使用项目原 pytest 入口。它长期负责跨 Harness 消息转换合同；没有为本次任务另建 runner。覆盖来源识别、工具配对、混合内容顺序、Claude 分支、DSH replacement/归档、未知结构、坏行、只读性、凭据模式替换、显式截断、输出拒绝覆盖及 CLI 不打印对话。

本轮先观察缺少转换器的失败，再实现；另观察内容顺序与异常元数据失败后修正。定向 **14 passed**。真实 Qt 审视、CLI schema 导出和转换器测试分别记录，彼此不代替原生恢复验收。无原生会话写入、无模型调用。全量检查与已知插件测试失败的最新结果统一见 [TESTING.md](TESTING.md)。

后续按顺序完成：DSH 插件 snapshot/import 能力 → 目标原生 reader 验证 → 明确续聊动作与受控实机验收。Claude 现场样本、附件复制、压缩日志原生导出、分支/compaction 的精确恢复和目标上下文预算计算仍未验收。
