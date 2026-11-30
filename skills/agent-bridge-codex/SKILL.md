---
name: agent-bridge-codex
description: Delegate an authorized task to Codex CLI or a connected Codex Desktop worker through Conductor. Use when the user asks another Harness to direct Codex, select a Codex model or provider for a dispatch, or review and rework a Codex delivery.
---

# Agent Bridge — Codex Executor

The current controller plans and independently reviews the work. Codex executes the individual task and returns a structured delivery through Conductor.

## 1. Connect and check availability

- Run `conductor_describe`. For an unbound global connection, call `conductor_connect` with the target project's absolute path and the current controller's real chat ID and host. Antigravity uses `host="antigravity"`. Cursor uses `host="cursor"` with `CURSOR_CONVERSATION_ID`. Verify the bound project, identity, and write access before using mutation tools.
- Check `availability.codex` and `configuration.stale`. A discoverable binary or mailbox heartbeat confirms the entry point. Execution is confirmed by a real attempt. If stale, use `conductor_config_reload` when the runtime permits it. For CLI resolution, check `codex_cli_bin` in the project config and use local `codex --version` or `codex exec --help`.
- For explicit routing, call `conductor_codex_models` to read the locally discovered models, configured providers, and `project_codex_route`. Use the exact IDs returned by the catalog. Query the configured provider remotely with `fetch_remote=true` only when live discovery is needed and authorized. Use `conductor_codex_configure` when the user wants to save project defaults.

## 2. Plan and choose the route

| Use | Executor reference |
| --- | --- |
| Run the local CLI using project defaults | `codex:cli` |
| Pin a CLI route for this task | `codex:mode=cli,model=<model-id>,provider=<provider-id>,effort=<level>` |
| Queue for an explicitly chosen Codex Desktop worker | `codex:mailbox` or `codex:desktop` |

Include only the options the user requested. Omitted CLI options resolve through project and Codex defaults, so check the project defaults before assuming a provider. Use the configured sandbox and supported effort for the selected model.

Use `conductor_plan_apply` with stable requirement/task IDs, a narrow scope, exclusions, and verifiable acceptance criteria. Use `task_type="code"` for ordinary coding, analysis, or verification. Specify the current independent controller as reviewer, typically `antigravity:default` or `cursor:default`. If the controller is also Codex, involve an authorized independent reviewer on another Harness before formal acceptance. Ask the worker to write the envelope's `delivery_path` using its task ID, attempt ID, and JSON schema, including partial or failed checks as observed.

## 3. Dispatch and follow the attempt

- Inspect `conductor_graph_get` and dispatch only ready tasks through `conductor_dispatch`. Record the returned attempt ID, workspace, and dispatch reference. Use an isolated committed baseline for worktree tasks. If dirty changes are essential, shared execution requires authorization for the affected workspace.
- Call `conductor_wait` in windows of up to 50 seconds. On timeout or uncertain dispatch, continue observing the original attempt with `conductor_status` or `conductor_reconcile`. Reuse the same request ID and arguments for replaying an uncertain operation. Use a new ID for a new operation.
- Inspect the attempt in **工作台 → Agent 消息**, or its `codex.stdout.log` and `codex.stderr.log` under the returned workspace's `.conductor/artifacts/<attempt_id>/`. Handle any native approval through the existing approval flow using the user's decision.

## 4. Verify, accept, or rework

- Once completed, fetch `conductor_delivery_get`. Check the attempt ID, files, and actual behavior against the acceptance criteria. Run independent verification and retain its evidence in the attempt workspace.
- Start formal review with `conductor_review_start`. Use `conductor_review_submit` to accept with verifiable evidence or reject with concrete findings. For authorized quality rework, call `conductor_rework` within the existing budget, dispatch the new ready attempt, and keep both histories. Use the separate `conductor_retry` path for an eligible drained infrastructure failure within its retry budget.

## 5. Desktop worker fallback

Use the mailbox only when the user chose that route and a Codex Desktop worker is ready for the intended project. The worker binds its own session and uses `conductor_worker_inbox`, `conductor_worker_claim`, and `conductor_worker_complete` with `harness="codex"`. It writes the delivery before reporting completion. Report a missing worker or CLI as an execution blocker and retain the requested route.
