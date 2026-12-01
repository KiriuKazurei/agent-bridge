"""Launch the native window once per bound project."""
import json
import os
import subprocess
import sys
import time

from conductor.agent_probe import process_state
from conductor.models import ROOT


def ensure_desktop(gateway):
    root = gateway.ledger.root
    with gateway.ledger.configuration_guard():
        for filename in ("approval-bridge.json", "desktop-launch.json"):
            try:
                path = root / filename
                data = json.loads(path.read_bytes())
                stamp = data.get("started_at", path.stat().st_mtime)
                if filename == "desktop-launch.json" and time.time() - stamp > 30:
                    continue
                if process_state(data.get("pid"), stamp) == "present":
                    return "running"
            except (ValueError, OSError):
                continue
        executable = ROOT / ".run-data/desktop/app/ConductorDesktop.exe"
        if os.name != "nt" or not executable.is_file():
            return "unavailable"
        python = ROOT / ".venv/Scripts/python.exe"
        child = subprocess.Popen([str(executable), "--project", str(gateway.context.project_path),
                                  "--source", str(ROOT), "--python", str(python if python.is_file() else sys.executable)],
                                 cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (root / "desktop-launch.json").write_text(json.dumps({"pid": child.pid, "started_at": time.time()}), encoding="utf-8")
        return "started"
