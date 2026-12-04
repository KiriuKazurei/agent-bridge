---
name: agent-bridge-claude
description: Dispatch tasks to Claude Code (`claude` CLI or MCP worker) through Agent Bridge v2.
---

# Agent Bridge v2 — Claude Code Executor

Use Agent Bridge MCP tools directly to delegate tasks to Claude Code.

## Workflow

1. **Dispatch**: Call `bridge_dispatch` with:
   - `executor="claude"`
   - `prompt`: full task prompt
   - `title`: short title
   - `mode`: `"auto"` (inherits GUI default, otherwise prefers local `claude` CLI and falls back to `"mcp"`)
   - `model`: optional — omit when the user didn't specify a model in chat so Agent Bridge inherits the default pinned in the GUI **转发路由** page.
   - `project_path`: absolute workspace path
   - `caller_host` and `caller_model`: your own host and model name so the GUI Routing view shows who directs whom.
   - `lifecycle`: optional (`"attached"` default — terminates if this MCP server exits; pass `"detached"` for long-running jobs that should survive host reloads).
2. **Track progress**: Call `bridge_wait(task_ids=[...], timeout_seconds=45)`, `bridge_status(task_id=...)`, or `bridge_probe()`.
3. **Stop anytime**: Call `bridge_cancel(task_id=...)` to kill the CLI process tree immediately.
4. **MCP worker mode**: When Claude Code acts as an MCP worker, call `worker_poll(host="claude", model=...)`, `worker_progress`, and `worker_complete`.

## CLI Fallback (when MCP is unavailable)

Use the one-shot `agent-bridge` CLI (or `python -m conductor.cli`) with JSON output:

```powershell
agent-bridge dispatch --executor claude --project "E:\proj" --caller-host codex --prompt-file task.md --wait 45
agent-bridge status t-20261204-xxxx --project "E:\proj"
agent-bridge wait t-20261204-xxxx --timeout 45 --project "E:\proj"
agent-bridge cancel t-20261204-xxxx --project "E:\proj"
```

- `--wait N` defaults to `--lifecycle attached` (Ctrl+C or timeout cancels the task); pass `--lifecycle detached` to keep running in the background.
- Without `--wait`, tasks default to `detached`.
