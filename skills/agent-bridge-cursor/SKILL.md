---
name: agent-bridge-cursor
description: >-
  Orchestrate and delegate coding, refactoring, and multimodal (Grok image/video)
  tasks to the local Cursor Agent CLI (`cursor-agent`) via the Agent Bridge
  (`conductor`) MCP server, including bounded waiting, visual/file inspection,
  automatic rejection with rework findings, and formal acceptance. Activate this
  skill whenever the user asks Antigravity to call Cursor, use Cursor's Grok
  image generation, dispatch tasks to Cursor CLI, or run an automated
  Antigravity-to-Cursor review/rework loop.
---

# Agent Bridge — Cursor CLI Orchestration Skill

Use this skill when acting as the **Antigravity (`host="antigravity"`)** controller to automatically dispatch tasks to **`cursor-agent` CLI** through the `conductor` MCP server, inspect deliveries, drive rework loops when defects are found, and formally accept completed work.

> **Scope**: This skill is dedicated specifically to the **Cursor CLI (`cursor-agent`)** execution backend. Other CLIs should use their own `agent-bridge-<cli>` skills.

---

## 1. Connect & Preflight Check

1. **Bind the current workspace** (once per conversation):
   - Call `conductor_connect` with:
     - `project_path`: absolute path of the active workspace
     - `host`: `"antigravity"`
     - `session_id`: current conversation ID (never reuse a DSH or Cursor session ID)
     - `owner`: `"agy-main"` (or a concise identifier)
2. **Verify Cursor CLI availability**:
   - Call `conductor_describe` and inspect `availability.cursor.available`.
   - If `available` is `false`, check `<project>/.conductor/config.toml` and ensure:
     ```toml
     cursor_agent_bin = "D:\\Applications\\CLI\\cursor-agent\\cursor-agent.cmd"
     cursor_extra_args = ["--trust", "--force"]
     ```
     Then call `conductor_config_reload` (requires no active/un-drained tasks).
   - `--trust` and `--force` are required so `cursor-agent -p` can trust the workspace and write files / `delivery.json` non-interactively without hanging on prompts.

---

## 2. Plan & Task Configuration (`conductor_plan_apply`)

Always assign `reviewer: "antigravity:default"` so reviewer separation (`executor != reviewer`) is satisfied and Antigravity performs inline acceptance.

### A. Code / File Tasks
- `task_type`: `"code"`
- `executor`: `"cursor:cli"` (uses default model) or `"cursor:model=<model_id>"`
- `scope` / `out_of_scope`: state exact allowed files and forbidden edits.

### B. Grok Image / Multimodal Media Tasks
- `task_type`: `"media"` (automatically skips Git worktree creation and provisions `.conductor/artifacts/<attempt_id>/media/`)
- `executor`: `"cursor:model=grok-4.7-medium"` (or `grok-4.7-high` / `grok-4.7-medium-fast`; check `cursor-agent --list-models` if another model is requested)
- `media_spec`: specify `output_kinds` (e.g. `["image"]`), `format` (`"png"`), `aspect_ratio` (`"16:9"`), `count`, and `style_notes`.
- **Mandatory rules to include in task `description`**:
  1. Must invoke Cursor's native `GenerateImage` / Grok image capability — **strictly forbid drawing placeholder images via Python/PIL/SVG scripts**. If no native image tool is available, report honestly in `summary`.
  2. Save the final image (converted to requested format if needed, e.g. valid PNG magic bytes) inside `media_output_dir`.
  3. Compute exact `size_bytes` and 64-char lowercase `sha256`, and register the file in `delivery.json` under `artifacts[]` (`artifact_id`, `kind`, `path`, `mime_type`, `size_bytes`, `sha256`, `width`, `height`, `model_used`). Never inline Base64 image data into `delivery.json`.

---

## 3. Dispatch & Bounded Wait Loop

1. **Dispatch**:
   - Call `conductor_dispatch(request_id=<unique_id>, task_id=<task_id>)`.
   - If `workspace_dirty` is returned on a repo with uncommitted local changes and serial execution in the current checkout is acceptable, call `conductor_configure(workspace_mode="shared")` and retry `conductor_dispatch` with a **new** `request_id`.
2. **Wait (strictly bounded, never re-dispatch on timeout)**:
   - Call `conductor_wait(task_ids=[<task_id>], timeout_seconds=50)` (the server caps `timeout_seconds` at **50 seconds**).
   - If `timed_out: true` and status is still `running`, **do NOT cancel or re-dispatch** — simply call `conductor_wait` again until status transitions to `completed`, `blocked`, or `failed`.
   - For long image generation runs, you may inspect `.conductor/artifacts/<attempt_id>/` (e.g. `media/` or `cursor.stderr.log`) between waits to observe progress.

---

## 4. Verification, Rejection/Rework, and Acceptance

1. **Fetch delivery & inspect real artifacts**:
   - Call `conductor_delivery_get(task_id=<task_id>)`.
   - **Never accept blindly**:
     - For code/data tasks: read the modified files or run verification checks.
     - For image tasks: **visually inspect the generated image using `read_file`** on `artifact.path` to verify visual quality and adherence to the prompt.
2. **Start formal review**:
   - Call `conductor_review_start(request_id=<unique_id>, task_id=<task_id>, reviewer_ref="antigravity:default")`.
3. **Branch on verification outcome**:
   - **Pass → Accept**:
     - Call `conductor_review_submit` with `decision: "accept"`, `findings: []`, and verifiable `evidence`:
       - Media tasks: `[{"kind": "artifact", "path": "<abs_path>", "sha256": "<sha256>", "mime_type": "<mime>", "size_bytes": <int>}]`
       - Code tasks: `[{"kind": "log", "path": "<abs_path>"}]` or `[{"kind": "command", "command": "...", "exit_code": 0, "path": "<log_path>"}]`
   - **Defect Found → Reject & Auto-Rework**:
     - Call `conductor_review_submit` with `decision: "reject"`, concrete `findings` (`severity: "blocker" | "major"`, stating both the exact defect and the concrete fix method), and supporting `evidence`.
     - Call `conductor_rework(request_id=<unique_id>, task_id=<task_id>)` to open the next attempt (within `rework_limit`).
     - Call `conductor_dispatch(request_id=<new_unique_id>, task_id=<task_id>)` — Agent Bridge automatically injects `## rework_findings` into the next `cursor-agent` prompt.
     - Repeat Step 3 and Step 4 until accepted or budget is exhausted.

---

## 5. Notes & Fallbacks

- **Idempotency**: Every mutating `conductor_*` call requires a fresh unique `request_id`.
- **Zero-CLI Desktop Fallback**: Only use `executor: "cursor:desktop"` (mailbox mode) when `cursor-agent` CLI is unavailable and the user explicitly wants an open Cursor IDE chat window to claim tasks via `conductor_worker_inbox` / `conductor_worker_claim` / `conductor_worker_complete`.
- **Useful Cursor CLI Diagnostics**:
  - List models: `cursor-agent --list-models`
  - Check auth: `cursor-agent status`
