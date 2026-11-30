# Agent Bridge MCP 功能架构与管理入口设计

本文档定义 `Agent Bridge`（`Conductor`）的 `MCP` (Model Context Protocol) 双向集成架构、多宿主配置管理规范、安全热重载协议，以及桌面端「Agent 接入」页的 MCP 管理流程。

---

## 1. 背景与设计目标

`Agent Bridge` 在本地多代理协同体系中承担双重 `MCP` 角色：

1. **作为标准 `MCP` Server（被宿主接入）**：通过 `conductor.mcp_server` 提供统一的任务编排、需求追踪、DAG 依赖、派发、多模态交付查询、验收与审批工具集，供 `Antigravity` (`Agy`)、`Cursor`、`Codex` 等主控宿主接入。
2. **作为 `MCP` 生命周期与配置管理器（控制面）**：由于 `Antigravity` 当前尚未在 GUI 侧提供面向普通用户的独立 `MCP` 集中管理与诊断面板（主要依赖手动编辑 `~/.gemini/config/mcp_config.json`），且多宿主（`Antigravity` / `Cursor` / `Codex`）的配置格式与路径各不相同，`Agent Bridge` 需要在自身控制面与桌面端「Agent 接入」页提供统一入口，实现**一键注册、安全备份、代次热重载与只读健康探针**。

---

## 2. 多宿主 MCP 配置规范对比

| 宿主 | 全局配置文件路径 | 格式 | 顶层键 | Conductor 条目路径 | 支持的传输方式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Antigravity (`antigravity`)** | `~/.gemini/config/mcp_config.json`（支持环境变量 `ANTIGRAVITY_CONFIG_HOME` 覆盖） | `JSON` | `mcpServers` | `mcpServers.conductor` | `Stdio`、`Streamable HTTP`（不支持旧版 HTTP+SSE） |
| **Cursor (`cursor`)** | `~/.cursor/mcp.json`（支持 `CURSOR_HOME` 覆盖） | `JSON` | `mcpServers` | `mcpServers.conductor` | `Stdio`、`Streamable HTTP` |
| **Codex (`codex`)** | `~/.codex/config.toml`（支持 `CODEX_HOME` 覆盖） | `TOML` | `mcp_servers` | `[mcp_servers.conductor]` | `Stdio` |

### 2.1 Antigravity (`mcp_config.json`) 标准条目示例

`Antigravity` 的 Stdio 传输规范使用 `command`、`args`、`env`（不依赖非标准的 `cwd` 字段）。为确保在任意工作区下都能正确导入 `conductor` 模块，注册条目通过 `PYTHONPATH` 注入项目根路径：

```json
{
  "mcpServers": {
    "conductor": {
      "command": "E:\\AI\\agent bridge\\.venv\\Scripts\\python.exe",
      "args": ["-m", "conductor.mcp_server"],
      "env": {
        "PYTHONPATH": "E:\\AI\\agent bridge",
        "CONDUCTOR_MCP_RELOAD": "0"
      }
    }
  }
}
```

> 说明：
> - `Antigravity` 同时支持在插件包内通过 `plugins/<plugin_name>/mcp_config.json` 声明插件级 `MCP` 服务；`Agent Bridge` 默认管理用户级全局配置 `~/.gemini/config/mcp_config.json`，使其在所有工作区可用。
> - `Antigravity` 也支持 `Streamable HTTP` 远程传输（`{"url": "https://.../mcp"}`），未来若 `Agent Bridge` 提供远程多机协同端点，可平滑扩展为 `Streamable HTTP` 传输。

### 2.2 Cursor (`mcp.json`) 标准条目示例

```json
{
  "mcpServers": {
    "conductor": {
      "command": "E:\\AI\\agent bridge\\.venv\\Scripts\\python.exe",
      "args": ["-m", "conductor.mcp_server"],
      "cwd": "E:\\AI\\agent bridge",
      "env": {
        "CONDUCTOR_MCP_RELOAD": "0"
      }
    }
  }
}
```

### 2.3 Codex (`config.toml`) 标准条目示例

```toml
[mcp_servers.conductor]
command = "E:\\AI\\agent bridge\\.venv\\Scripts\\python.exe"
args = ["-m", "conductor.mcp_server"]
cwd = "E:\\AI\\agent bridge"

[mcp_servers.conductor.env]
CONDUCTOR_MCP_RELOAD = "0"
```

---

## 3. 安全边界与代次热重载协议

对任何宿主配置文件的写入操作必须严格遵守以下安全不变量（由 `conductor/mcp_reload.py` 与 `conductor/mcp_manager.py` 强制执行）：

1. **拒绝符号链接与超大文件**：若目标配置文件为符号链接或体积超过 `1 MiB`，立即中止并报错，禁止改写。
2. **最小变更面（隔离其他服务）**：仅读取和修改 `conductor` 对应节点；其他 `MCP` 服务器的配置、密钥、环境变量必须逐字节或语义保持不变，回执中严禁回显其他服务器的凭证。
3. **操作前强制备份**：每次 `install` / `uninstall` 写入前，将原配置文件备份至宿主目录下的 `backups/conductor-<timestamp>-<rand>/`。
4. **原子替换写入**：先写入同目录临时文件并 `fsync`，再通过 `os.replace` 原子替换目标文件；若多宿主批处理中任意一步失败，回滚已写入文件。
5. **代次热重载（Generation Bump）**：
   - `POST /api/mcp/reload` 或桌面端「一键重启」会生成新的 `generation` UUID，更新各已注册宿主配置中的 `env.CONDUCTOR_MCP_RELOAD`，并写入 `.conductor/runtime-restart.json` 通知运行中的 `mcp_supervisor` 重启业务工作进程；
   - 不中断正在执行的原生子任务，也不修改任务账本或预算。

---

## 4. 控制面 HTTP API 契约

以下接口由 `conductor/panel.py` 承载，均要求 `human` 令牌鉴权（不暴露给未授权插件）：

### 4.1 `GET /api/mcp/status`
扫描并返回所有受支持宿主的 `MCP` 注册状态与服务器能力概览：

```json
{
  "checked_at": 1763880000.0,
  "server": {
    "version": "0.2.0",
    "protocol": "2024-11-05",
    "tool_count": 31,
    "multimodal_schema": "v2"
  },
  "hosts": [
    {
      "host": "antigravity",
      "label": "Antigravity (Agy)",
      "config_path": "C:\\Users\\...\\.gemini\\config\\mcp_config.json",
      "config_exists": true,
      "registered": true,
      "status": "registered",
      "reload_generation": "0",
      "command": "...\\python.exe",
      "detail": "已注册 Conductor Stdio MCP",
      "entry_preview": { "command": "...", "args": ["-m", "conductor.mcp_server"] }
    },
    {
      "host": "cursor",
      "label": "Cursor",
      "config_path": "C:\\Users\\...\\.cursor\\mcp.json",
      "config_exists": true,
      "registered": true,
      "status": "registered",
      "reload_generation": "0"
    },
    {
      "host": "codex",
      "label": "Codex",
      "config_path": "C:\\Users\\...\\.codex\\config.toml",
      "config_exists": false,
      "registered": false,
      "status": "not_registered"
    }
  ]
}
```

### 4.2 `POST /api/mcp/install`
为指定宿主幂等注册或更新 `conductor` `MCP` 配置：
- 请求体：`{"host": "antigravity" | "cursor" | "codex", "apply": true}`
- 响应：包含 `host`、`config_path`、`changed`、`backup`、`status`。

### 4.3 `POST /api/mcp/uninstall`
从指定宿主配置中安全移除 `conductor` 条目（保留其他所有 `MCP` 配置）：
- 请求体：`{"host": "antigravity" | "cursor" | "codex"}`
- 响应：包含 `host`、`removed`、`backup`。

### 4.4 `POST /api/mcp/reload`
触发已注册宿主的 `CONDUCTOR_MCP_RELOAD` 代次更新及当前项目重启信号：
- 请求体：`{"request_id": "<uuid>"}`
- 响应：返回 `antigravity`、`cursor`、`codex` 各自的更新结果。

### 4.5 `POST /api/mcp/probe`
执行一次无副作用的本地 Stdio `MCP` 握手自检（发送 `initialize` + `tools/list`，不修改任何项目账本）：
- 请求体：`{}`
- 响应：返回 `ok`、`latency_ms`、`protocol_version`、`tool_count`、`tool_names` 及任何错误诊断信息。

---

## 5. 桌面端「Agent 接入」

- 宿主行合并项目连接证据和 MCP 注册目录。目录由 `GET /api/mcp/status` 返回，目前包含 Codex、Cursor 和 Antigravity。宿主尚无会话时，也可在该页完成注册。
- 每个宿主的滑块注册或移除用户配置中的 `conductor` 条目。操作完成后重新读取配置。配置解析失败时，在 MCP 详情中显示错误并禁用写入。
- 行内「MCP 详情」显示配置路径、传输方式、代次和脱敏预览，可更新已注册的条目并查看备份回执。页首「MCP 工具」提供本地握手自检和全部已注册宿主的代次热重载。
- DSH 在同页按 Profile 管理 Conductor 插件。插件自己的会话级 MCP 生命周期由插件控制面处理，详见 [DSH 插件协议](DSH_PLUGIN_SPEC.md)。
