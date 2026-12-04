---
name: agent-bridge-cursor
description: Dispatch coding or multimodal tasks to Cursor Agent (`cursor-agent` CLI or MCP worker) through Agent Bridge v2.
---

# Agent Bridge v2 — Cursor Executor

Use Agent Bridge MCP tools directly to delegate tasks to Cursor.

## Workflow

1. **Dispatch**: Call `bridge_dispatch` with:
   - `executor="cursor"`
   - `prompt`: full task prompt
   - `title`: short title
   - `mode`: `"auto"` (inherits GUI default, otherwise prefers local `cursor-agent` CLI and falls back to `"mcp"`)
   - `model`: optional — omit when the user didn't specify a model in chat so Agent Bridge inherits the default pinned in the GUI **转发路由** page.
   - `project_path`: absolute workspace path
   - `caller_host` and `caller_model`: your own host and model name for the model-to-model Routing view.
   - `lifecycle`: optional (`"attached"` default — terminates if this MCP server exits; pass `"detached"` for long-running jobs that should survive host reloads).
2. **Track progress**: Call `bridge_wait(task_ids=[...], timeout_seconds=45)`, `bridge_status(task_id=...)`, or `bridge_probe()`.
3. **Stop anytime**: Call `bridge_cancel(task_id=...)` to immediately terminate execution.
4. **MCP worker mode**: When Cursor runs as an MCP worker, call `worker_poll(host="cursor", model=...)`, `worker_progress`, and `worker_complete`.

## CLI Fallback (when MCP is unavailable)

Use the one-shot `agent-bridge` CLI (or `python -m conductor.cli`) with JSON output:

```powershell
agent-bridge dispatch --executor cursor --project "E:\proj" --caller-host claude --prompt-file task.md --wait 45
agent-bridge status t-20261204-xxxx --project "E:\proj"
agent-bridge wait t-20261204-xxxx --timeout 45 --project "E:\proj"
agent-bridge cancel t-20261204-xxxx --project "E:\proj"
```

- `--wait N` defaults to `--lifecycle attached` (Ctrl+C or timeout cancels the task); pass `--lifecycle detached` to keep running in the background.
- Without `--wait`, tasks default to `detached`.
