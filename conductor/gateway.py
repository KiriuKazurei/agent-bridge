"""Business orchestration facade: requirements, DAG, dispatch, review, and handoff."""

from __future__ import annotations

import json
import os
import shlex
import subprocess

from conductor import __version__
from conductor.agent_probe import ProjectProbe
from conductor.adapters.herdr import CliHerdrBackend
from conductor.adapters.registry import AdapterRegistry
from conductor.config import CODEX_ROUTE_KEYS, ConductorConfig, config_revision, load_or_create_config, patch_config, resolve_herdr_bin
from conductor.context import BrainContext
from conductor.errors import ConductorError
from conductor.failures import CLASSIFIER_REVISION
from conductor.gateway_execution import GatewayExecutionMixin
from conductor.gateway_planning import GatewayPlanningMixin, _object
from conductor.gateway_review import GatewayReviewMixin
from conductor.idempotency import IdempotencyStore
from conductor.ledger import Ledger
from conductor.workspaces import WorkspaceManager


def default_command_runner(command: str, cwd: str) -> tuple[int, str]:
    args = (
        [r"C:\Program Files\PowerShell\7\pwsh.exe", "-Command", command]
        if os.name == "nt"
        else shlex.split(command)
    )
    if not args:
        raise ConductorError("invalid_args", "空命令")
    completed = subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


class Gateway(GatewayPlanningMixin, GatewayExecutionMixin, GatewayReviewMixin):
    def __init__(
        self,
        context: BrainContext,
        ledger: Ledger,
        registry: AdapterRegistry,
        config: ConductorConfig,
        command_runner=None,
    ):
        self.context = context
        self.ledger = ledger
        self.registry = registry
        self.config = config
        self.command_runner = command_runner or default_command_runner
        self.workspaces = WorkspaceManager(context.project_path, config.workspace_mode)
        self.connected = False
        self.idempotency = IdempotencyStore(ledger, context.owner_scope)
        from conductor.approvals import ApprovalBroker

        self.approvals = ApprovalBroker(self)
        self.agent_probe = ProjectProbe(self)

    def connect(self) -> dict:
        if self.context.session_binding != "user_bound" or not self.context.session_id:
            raise ConductorError("session_unbound", "需要显式 user_bound session_id，变更工具才会放行")
        self.ledger.register_brain(self.context.public())
        self.connected = True
        return {"connected": True, **self.context.public()}

    def describe(self) -> dict:
        disk_rev = config_revision(self.ledger.root / "config.toml")
        return {
            "server": "conductor",
            "version": __version__,
            "connected": self.connected,
            "brain": self.context.public(),
            "policy": self.config.public(),
            "configuration": {
                "effective_revision": self.config.revision,
                "disk_revision": disk_rev,
                "stale": self.config.revision != disk_rev,
            },
            "executors": self.registry.executor_names(),
            "availability": self.registry.availability(),
            "reviewers": self.registry.reviewer_names(),
            "dsh_route": {
                "parent_session_id": self.config.dsh_session_id,
                "provider": self.config.dsh_provider,
                "model": self.config.dsh_model,
                "reasoning_effort": self.config.dsh_reasoning_effort,
            },
            "codex_route": {
                "default_model": self.config.codex_default_model,
                "default_provider": self.config.codex_default_provider,
                "reasoning_effort": self.config.codex_reasoning_effort,
                "exec_mode": self.config.codex_exec_mode,
                "sandbox": self.config.codex_sandbox,
            },
            "brains": self.ledger.list_brains() if self.connected else [],
        }

    def _check_config_current(self):
        path = self.ledger.root / "config.toml"
        if config_revision(path) != self.config.revision and not self._reload_codex_route(path):
            raise ConductorError("config_stale", "磁盘配置已变化；先调用 conductor_config_reload，禁止用旧策略派发")

    def _reload_codex_route(self, path, *, apply_with_pending_policy=False):
        fresh = load_or_create_config(path)
        fresh.herdr_bin = resolve_herdr_bin(fresh.herdr_bin)
        fresh.herdr_pane = os.environ.get("CONDUCTOR_HERDR_PANE") or fresh.herdr_pane
        policy_current = fresh.non_route_policy() == self.config.non_route_policy()
        if policy_current or apply_with_pending_policy:
            route = {key: getattr(fresh, key) for key in CODEX_ROUTE_KEYS}
            if policy_current:
                route["revision"] = fresh.revision
            self.config.__dict__.update(route)
        return policy_current

    def save_codex_route(self, values):
        if not CODEX_ROUTE_KEYS.issuperset(values):
            raise ValueError("invalid Codex route fields")
        path = self.ledger.root / "config.toml"
        with self.ledger.configuration_guard():
            if values:
                patch_config(path, values)
            self._reload_codex_route(path, apply_with_pending_policy=True)

    def _assert_quiescent(self, *, sync=True):
        if sync:
            self._sync_all()
        for task in self.ledger.list_tasks():
            attempt = self.ledger.latest_attempt(task["task_id"])
            runtime = json.loads((attempt or {}).get("runtime_json") or "{}")
            if task["status"] in {"dispatched", "running", "cancelling"} or runtime.get("dispatch_state") in {"sending", "unknown"}:
                raise ConductorError("project_busy", "仍有原执行、取消或未知派发；不能切换执行策略")
            if task["status"] == "blocked":
                adapter = self.registry.executor_for(attempt["executor_ref"])
                if not runtime.get("agent_name") or adapter.poll(self._handle(attempt, runtime)) not in {
                    "idle",
                    "done",
                    "failed",
                    "cancelled",
                }:
                    raise ConductorError("project_busy", "仍有原执行、审批或未知状态；不能切换执行策略")

    def configure(self, values: dict | None = None) -> dict:
        self._need_write()
        if values is not None and CODEX_ROUTE_KEYS.issuperset(values):
            self.save_codex_route(values)
            return self.describe()
        if values is None:
            with self.ledger.configuration_guard():
                if self._reload_codex_route(self.ledger.root / "config.toml"):
                    return self.describe()
        self._sync_all()
        with self.ledger.configuration_guard():
            self._assert_quiescent(sync=False)
            path = self.ledger.root / "config.toml"
            if values:
                patch_config(path, values)
            fresh = load_or_create_config(path)
            fresh.herdr_bin = resolve_herdr_bin(fresh.herdr_bin)
            self.config.__dict__.update(fresh.__dict__)
            self.workspaces = WorkspaceManager(self.context.project_path, self.config.workspace_mode)
            from conductor.adapters.dsh_desktop import DshDesktopAdapter

            self.registry.desktop = DshDesktopAdapter(self.context.project_path, self.config)
            if isinstance(self.registry.herdr, CliHerdrBackend):
                self.registry.herdr.command = [self.config.herdr_bin]
                self.registry.herdr.pane_id = self.config.herdr_pane
        return self.describe()

    def _default_reviewer(self) -> str:
        if self.context.host == "cursor" and self.config.default_reviewer == "codex:default":
            return "cursor:default"
        if self.context.host == "antigravity" and self.config.default_reviewer == "codex:default":
            return "antigravity:default"
        return self.config.default_reviewer

    def _require_task(self, task_id: str) -> dict:
        task = self.ledger.get_task(task_id)
        if task is None:
            raise ConductorError("not_found", f"任务不存在: {task_id}")
        return task

    def _need_connect(self) -> None:
        if not self.connected:
            raise ConductorError("not_connected", "先调用 conductor_connect")

    def _need_write(self) -> None:
        self._need_connect()
        if not self.context.can_mutate():
            raise ConductorError("access_denied", "当前连接不能修改账本")

    def _need_task_write(self, task: dict) -> None:
        self._need_write()
        if task["owner_brain_id"] == self.context.brain_id:
            return
        if self.ledger.has_handoff(self.context.brain_id, task["task_id"]):
            return
        raise ConductorError("not_owner", "任务属于其他主控；需要 handoff 后才能派发或验收")

    @staticmethod
    def _text(value, label: str, allow_empty: bool = False) -> str:
        if not isinstance(value, str):
            raise ConductorError("invalid_args", f"{label} 必须是字符串")
        if not allow_empty and not value.strip():
            raise ConductorError("invalid_args", f"{label} 不能为空")
        return value

    @staticmethod
    def _unique(values: list[str], label: str) -> None:
        if len(values) != len(set(values)):
            raise ConductorError("invalid_args", f"{label} 重复")


def build_gateway(
    context: BrainContext,
    *,
    backend=None,
    intercom=None,
    acp_runner=None,
    command_runner=None,
    cursor_runner=None,
    antigravity_runner=None,
    codex_runner=None,
) -> Gateway:
    ledger = Ledger(context.project_path)
    config = load_or_create_config(ledger.root / "config.toml")
    config.herdr_bin = resolve_herdr_bin(config.herdr_bin)
    env_pane = os.environ.get("CONDUCTOR_HERDR_PANE")
    if env_pane:
        config.herdr_pane = env_pane
    if backend is None:
        backend = CliHerdrBackend(
            command=[config.herdr_bin],
            pane_id=config.herdr_pane,
            cwd=str(context.project_path),
        )
    registry = AdapterRegistry(
        backend,
        config,
        intercom=intercom,
        acp_runner=acp_runner,
        project=context.project_path,
        cursor_runner=cursor_runner,
        antigravity_runner=antigravity_runner,
        codex_runner=codex_runner,
    )
    return Gateway(context, ledger, registry, config, command_runner=command_runner)


__all__ = ["Gateway", "_object", "build_gateway", "default_command_runner"]
