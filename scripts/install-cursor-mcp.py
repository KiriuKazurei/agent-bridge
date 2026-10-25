"""Register the local Conductor runtime in Cursor's user-level mcp.json."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def conductor_entry(executable: Path) -> dict:
    return {"command": str(executable), "args": ["-m", "conductor.mcp_server"], "cwd": str(ROOT)}


def install(cursor_home: Path, *, apply: bool) -> dict:
    executable = Path(sys.executable).resolve()
    path = cursor_home / "mcp.json"
    original = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    data = json.loads(original) if original.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("mcp.json 顶层必须是对象；原文件未修改")
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    if not isinstance(servers, dict):
        raise ValueError("mcpServers 必须是对象；原文件未修改")
    entry = conductor_entry(executable)
    changed = servers.get("conductor") != entry
    receipt = {"config": str(path), "command": entry["command"], "cwd": entry["cwd"], "mode": "global",
               "servers": sorted(set(servers) | {"conductor"}), "changed": [str(path)] if changed else [], "apply": apply}
    if apply and changed:
        backup = cursor_home / "backups" / ("conductor-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
        backup.mkdir(parents=True, exist_ok=False)
        if path.exists():
            shutil.copy2(path, backup / path.name)
        servers["conductor"] = entry
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".new")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(path)
        receipt["backup"] = str(backup)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cursor-home", type=Path, default=Path(os.environ.get("CURSOR_HOME", str(Path.home() / ".cursor"))))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(install(args.cursor_home, apply=args.apply), ensure_ascii=False))
