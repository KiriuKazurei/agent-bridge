---
name: agent-bridge-codex
description: Dispatch tasks to Codex (via `codex exec` CLI or MCP worker) through Agent Bridge v2, monitor active probe progress, cancel or rerun directly without bureaucratic gates.
---

# Agent Bridge v2 — Codex Executor

Use Agent Bridge MCP tools directly to delegate tasks to Codex and track execution.

## Workflow

1. **Discover models & pinned defaults (optional)**: Call `bridge_models` to inspect available Codex models, third-party injected catalogs, providers, reasoning efforts, and any `defaults.codex` pinned by the user in the desktop **转发路由** view.
2. **Dispatch immediately**: Call `bridge_dispatch` with:
   - `executor="codex"`
   - `prompt`: clear task instructions
   - `title`: short task label
   - `mode`: `"auto"` (inherits user-pinned mode, otherwise prefers local `codex` CLI and falls back to `"mcp"`)
   - `model`, `provider`, `reasoning_effort`: optional — **omit them when the user didn't specify a model in chat** so Agent Bridge automatically inherits the model pinned in the GUI **转发路由** page (or Codex's active default model).
   - `project_path`: absolute workspace path
   - `caller_host` and `caller_model`: your own host and model name so the GUI Routing view clearly displays **which model is directing Codex**.
   - `lifecycle`: optional (`"attached"` default — terminates if this MCP server exits; pass `"detached"` for long-running jobs that should survive host reloads).
3. **Wait & monitor**: Call `bridge_wait(task_ids=[...], timeout_seconds=45)` or `bridge_status(task_id=...)` to inspect live stdout/stderr tail and active probe health. Use `bridge_probe` to inspect both controller and executor liveness.
4. **Cancel if needed**: Call `bridge_cancel(task_id=...)` to immediately terminate the CLI process tree or cancel a queued MCP task.
5. **MCP worker mode**: If Codex is acting as an MCP worker instead of CLI, poll with `worker_poll(host="codex", model=...)`, report progress with `worker_progress`, and finish with `worker_complete`.

## CLI Fallback (when MCP is unavailable)

Use the one-shot `agent-bridge` CLI (or `python -m conductor.cli`) with identical semantics and JSON output:

```powershell
agent-bridge dispatch --executor codex --project "E:\proj" --caller-host claude --prompt-file task.md --wait 45
agent-bridge status t-20261204-xxxx --project "E:\proj"
agent-bridge wait t-20261204-xxxx --timeout 45 --project "E:\proj"
agent-bridge cancel t-20261204-xxxx --project "E:\proj"
```

- `--wait N` defaults to `--lifecycle attached` (Ctrl+C or timeout cancels the task); pass `--lifecycle detached` to keep running in the background.
- Without `--wait`, tasks default to `detached`.
