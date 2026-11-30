"""Worker handles and the task envelope / delivery text format."""

from __future__ import annotations

import json
import re
import hashlib
from dataclasses import dataclass

from conductor.errors import ConductorError
from conductor.models import DELIVERY_BEGIN, DELIVERY_END, validate_delivery, validate_envelope

REPORT_FORMAT = (
    "完成所有操作后，将完整 UTF-8 JSON 写入 delivery_path；若工具支持，先写同目录临时文件再原子替换。"
    "仅在全部操作结束后写最终交付，不要把草稿放到最终路径。"
    "字段：task_id、attempt_id 必须使用本次标识；summary 为交付摘要；files 为改动路径数组；"
    "diff_stat 为字符串（纯媒体任务可为空字符串）；commands 仅允许 command/exit_code/output_path，不允许 note 等额外键；"
    "exit_code 已知时必须是实际整数，未知时省略，不能写 null 或伪造 0；说明统一写入 summary。"
    "checklist 为 item/ok 对象数组。若产出图片、视频、音频等多模态文件，请将文件保存至 media_output_dir（或任务工作区内），"
    "并在 artifacts 数组中登记每项的 artifact_id/kind/path/mime_type/size_bytes/sha256（禁止把 Base64 塞入 delivery.json）。"
    "不要只在终端打印交付；不要读取或复用旧交付。"
    "禁止用 README 或任何白名单外文件作权限探针；权限阻碍时停止验证并如实报告。"
)


@dataclass(frozen=True)
class WorkerSpec:
    workspace: str
    agent_name: str
    cwd: str
    kind: str
    launch_cmd: str
    use_shell_launch: bool = False


@dataclass(frozen=True)
class WorkerHandle:
    name: str
    kind: str
    pane_id: str
    cwd: str
    harness: str


def render_prompt(envelope: dict) -> str:
    validate_envelope(envelope)
    criteria = "\n".join(f"- {item}" for item in envelope["acceptance_criteria"])
    requirements = ", ".join(envelope["requirement_ids"])
    extra = []
    if envelope.get("task_type"):
        extra.append(f"task_type: {envelope['task_type']}")
    if envelope.get("media_output_dir"):
        extra.append(f"media_output_dir: {envelope['media_output_dir']}")
    extra_header = ("\n".join(extra) + "\n") if extra else ""
    media_sections = ""
    if envelope.get("inputs"):
        media_sections += "\n## inputs\n" + json.dumps(envelope["inputs"], ensure_ascii=False, indent=2) + "\n"
    if envelope.get("media_spec"):
        media_sections += "\n## media_spec\n" + json.dumps(envelope["media_spec"], ensure_ascii=False, indent=2) + "\n"
    return (
        "# Conductor Task\n"
        f"task_id: {envelope['task_id']}\n"
        f"attempt_id: {envelope['attempt_id']}\n"
        f"executor: {envelope['executor']}\n"
        f"requirements: {requirements}\n"
        f"{extra_header}\n"
        f"delivery_path: {envelope.get('delivery_path', '')}\n\n"
        "## goal\n"
        f"{envelope['goal']}\n\n"
        "## scope\n"
        f"{envelope['scope']}\n\n"
        "## out_of_scope\n"
        f"{envelope['out_of_scope']}\n\n"
        "## acceptance_criteria\n"
        f"{criteria}\n"
        f"{media_sections}\n"
        "## report_format\n"
        f"{envelope['report_format']}\n"
    )


def build_envelope(
    *,
    task_id: str,
    attempt_id: str,
    requirement_ids: list[str],
    goal: str,
    scope: str,
    out_of_scope: str,
    acceptance_criteria: list[str],
    executor: str,
    delivery_path: str | None = None,
    task_type: str | None = None,
    inputs: list[dict] | None = None,
    media_spec: dict | None = None,
    media_output_dir: str | None = None,
) -> dict:
    envelope = {
        "task_id": task_id,
        "attempt_id": attempt_id,
        "requirement_ids": requirement_ids,
        "goal": goal,
        "scope": scope,
        "out_of_scope": out_of_scope,
        "acceptance_criteria": acceptance_criteria,
        "executor": executor,
        "report_format": REPORT_FORMAT,
    }
    if delivery_path is not None:
        envelope["delivery_path"] = delivery_path
    if task_type:
        envelope["task_type"] = task_type
    if inputs:
        envelope["inputs"] = inputs
    if media_spec:
        envelope["media_spec"] = media_spec
    if media_output_dir:
        envelope["media_output_dir"] = media_output_dir
    validate_envelope(envelope)
    return envelope


def parse_delivery(text: str) -> dict | None:
    if not text or DELIVERY_BEGIN not in text:
        return None
    pattern = re.compile(
        re.escape(DELIVERY_BEGIN) + r"\s*(.*?)\s*" + re.escape(DELIVERY_END),
        re.DOTALL,
    )
    matches = pattern.findall(text)
    if not matches:
        if DELIVERY_BEGIN in text:
            raise ConductorError("delivery_unparseable", "发现交付标记但无法截取 JSON 块")
        return None
    raw = matches[-1].strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConductorError("delivery_unparseable", f"交付 JSON 无法解析: {exc}") from exc
    try:
        return validate_delivery(data)
    except ConductorError as exc:
        raise ConductorError("delivery_unparseable", exc.message) from exc


def delivery_block(delivery: dict) -> str:
    validate_delivery(delivery)
    return f"{DELIVERY_BEGIN}\n{json.dumps(delivery, ensure_ascii=False)}\n{DELIVERY_END}\n"


class HerdrPromptExecutor:
    """Shared Herdr pane prompt path for DSH, Pi, and WorkBuddy."""

    def __init__(
        self,
        herdr,
        *,
        harness: str,
        kind: str,
        launch_cmd: str,
        use_shell_launch: bool = False,
    ):
        self.herdr = herdr
        self.harness = harness
        self.kind = kind
        self.launch_cmd = launch_cmd
        self.use_shell_launch = use_shell_launch

    def agent_name(self, project_id: str, role: str = "exec", run_id: str = "") -> str:
        suffix = hashlib.sha256(f"{self.harness}:{run_id}".encode()).hexdigest()[:10]
        return f"cond-{project_id[:8]}-{role[:4]}-{suffix}"

    def resolve_launch(self, ref: str) -> str:
        target = ref.split(":", 1)[1] if ":" in ref else ""
        if target.startswith("profile="):
            profile = target.split("=", 1)[1]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", profile):
                raise ConductorError("invalid_args", "profile 只允许字母、数字、下划线和连字符")
            if self.harness == "dsh":
                return f"dsh {profile}"
        return self.launch_cmd

    def ensure_runtime(self, spec: WorkerSpec) -> WorkerHandle:
        pane_id = self.herdr.ensure_worker(
            workspace=spec.workspace,
            worker_name=spec.agent_name,
            kind=spec.kind,
            cwd=spec.cwd,
            launch_cmd=spec.launch_cmd,
            use_shell_launch=spec.use_shell_launch,
        )
        return WorkerHandle(
            name=spec.agent_name,
            kind=spec.kind,
            pane_id=pane_id,
            cwd=spec.cwd,
            harness=self.harness,
        )

    def open_for(self, *, project_id: str, cwd: str, ref: str, role: str = "exec", run_id: str = "") -> WorkerHandle:
        spec = WorkerSpec(
            workspace=f"cond-{project_id[:8]}",
            agent_name=self.agent_name(project_id, role, run_id),
            cwd=cwd,
            kind=self.kind,
            launch_cmd=self.resolve_launch(ref),
            use_shell_launch=self.use_shell_launch,
        )
        return self.ensure_runtime(spec)

    def dispatch_attempt(self, handle: WorkerHandle, prompt: str) -> str:
        return self.herdr.prompt(handle.name, prompt)

    def poll(self, handle: WorkerHandle) -> str:
        return self.herdr.status(handle.name)

    def collect_text(self, handle: WorkerHandle) -> str:
        return self.herdr.read(handle.name)

    def cancel(self, handle: WorkerHandle) -> None:
        self.herdr.cancel(handle.name)
