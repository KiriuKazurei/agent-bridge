---
name: agent-bridge-antigravity
description: Delegate an authorized task to Antigravity using the local agy CLI or a connected Antigravity Desktop worker through Conductor. Use when the user asks Codex, Cursor, or another Harness to direct Agy and independently verify or rework its delivery.
---

# Agent Bridge — Antigravity Executor

The current controller plans and independently reviews the work. Antigravity executes the individual task through Conductor.

## 1. Connect and check availability

- Run `conductor_describe`. For an unbound global connection, call `conductor_connect` with the target project's absolute path, the current controller's actual host, and its real chat ID. Codex uses `host="codex"` with `CODEX_THREAD_ID`. Cursor uses `host="cursor"` with `CURSOR_CONVERSATION_ID`. Verify the bound project, identity, and write access.
- Check `availability.antigravity` and `configuration.stale`. For CLI mode, verify that `cli_binary` resolves to the local `agy` command. For desktop mode, verify `mailbox_online` for this project. These checks establish a discoverable route. Execution is confirmed by a real attempt.
- The project config uses `antigravity_cli_bin` and `antigravity_exec_mode`. If settings were changed, use `conductor_config_reload` when the runtime permits it. Use local `agy --help` to inspect the installed CLI. The current adapter invokes `agy -p` in the attempt workspace and uses the CLI's configured model. If the user requires a specific model, confirm a supported way to select it before dispatch.

## 2. Plan and choose the route

| Use | Executor reference |
| --- | --- |
| Run headless with the local CLI | `antigravity:cli` |
| Queue for an explicitly chosen Antigravity Desktop worker | `antigravity:mailbox` or `antigravity:desktop` |

Use `conductor_plan_apply` with stable requirement/task IDs, a narrow file scope and exclusions, and verifiable acceptance criteria. Use `task_type="code"` for ordinary coding, analysis, or verification. Select the current independent controller as reviewer, typically `codex:default` or `cursor:default`. If the controller is also Antigravity, involve an authorized independent reviewer on another Harness before formal acceptance. Ask the worker to write the envelope's `delivery_path` using its task ID, attempt ID, and JSON schema, including partial or failed checks as observed.

## 3. Dispatch and follow the attempt

- Inspect `conductor_graph_get` and dispatch only ready tasks through `conductor_dispatch`. Record the returned attempt ID, workspace, and dispatch reference. Use an isolated committed baseline for worktree tasks. If dirty changes are essential, shared execution requires authorization for the affected workspace.
- Use `conductor_wait` in windows of up to 50 seconds. On timeout or uncertain dispatch, keep observing the original attempt with `conductor_status` or `conductor_reconcile`. Reuse the same request ID and arguments for replaying an uncertain operation. Use a new ID for a new operation.
- Check workbench task state and delivery. CLI output and errors are available in the returned workspace under `.conductor/artifacts/<attempt_id>/antigravity.stdout.log` and `antigravity.stderr.log`. Handle native approvals through the existing approval flow using the user's decision.

## 4. Verify, accept, or rework

- Once completed, fetch `conductor_delivery_get`. Check the attempt ID, files, and actual behavior against the acceptance criteria. Run independent verification and retain its evidence in the attempt workspace.
- Start formal review with `conductor_review_start`. Use `conductor_review_submit` to accept with verifiable evidence or reject with concrete findings. For authorized quality rework, call `conductor_rework` within the existing budget, dispatch the new ready attempt, and keep both histories. Use the separate `conductor_retry` path for an eligible drained infrastructure failure within its retry budget.

## 5. Desktop worker fallback

Use the mailbox only when the user chose that route and an Antigravity Desktop worker is ready for the intended project. The worker binds its own session and calls `conductor_worker_inbox`, `conductor_worker_claim`, and `conductor_worker_complete` with `harness="antigravity"`. It writes the delivery before reporting completion. Report a missing worker or CLI as an execution blocker and retain the requested route.
