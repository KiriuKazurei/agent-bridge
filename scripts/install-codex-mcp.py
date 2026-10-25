"""Register the local Conductor runtime in Codex's user-level configuration."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tomllib
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def replace_server(text: str, block: str) -> str:
    """Replace only conductor tables, preserving all other TOML bytes logically."""
    sections = list(re.finditer(r"(?m)^\[([^\r\n]+)\][ \t]*(?:#[^\r\n]*)?\r?$", text))
    spans = []
    for index, section in enumerate(sections):
        table = section.group(1)
        if table == "mcp_servers.conductor" or table.startswith("mcp_servers.conductor."):
            spans.append((section.start(), sections[index + 1].start() if index + 1 < len(sections) else len(text)))
    parsed = tomllib.loads(text)
    if "conductor" in parsed.get("mcp_servers", {}) and not spans:
        raise ValueError("Unsupported Conductor TOML declaration; original config retained")
    for start, end in reversed(spans):
        text = text[:start] + text[end:]
    updated = text.rstrip() + ("\n\n" + block if block else "\n")
    before = parsed.get("mcp_servers", {}).copy()
    after = tomllib.loads(updated).get("mcp_servers", {}).copy()
    before.pop("conductor", None)
    after.pop("conductor", None)
    if before != after:
        raise ValueError("Unrelated MCP entries changed; original config retained")
    return updated


def install(codex_home: Path, *, apply: bool, replace_project_override: bool = False) -> dict:
    executable = Path(sys.executable).resolve()
    block = ('[mcp_servers.conductor]\ncommand = ' + json.dumps(str(executable)) + '\n'
             'args = ["-m", "conductor.mcp_server"]\n'
             'cwd = ' + json.dumps(str(ROOT)) + '\n'
             'startup_timeout_sec = 20\ntool_timeout_sec = 60\nenabled = true\n')
    global_path = codex_home / "config.toml"
    targets = [(global_path, block)]
    local = ROOT / ".codex" / "config.toml"
    if replace_project_override and local.exists():
        targets.append((local, ""))
    changes = []
    for path, entry in targets:
        original = path.read_text(encoding="utf-8-sig") if path.exists() else ""
        updated = replace_server(original, entry)
        if original != updated:
            changes.append((path, updated))
    backup = codex_home / "backups" / ("conductor-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
    receipt = {"config": str(global_path), "command": str(executable), "mode": "global",
               "changed": [str(path) for path, _ in changes], "apply": apply}
    if apply and changes:
        backup.mkdir(parents=True, exist_ok=False)
        for index, (path, updated) in enumerate(changes):
            if path.exists():
                shutil.copy2(path, backup / (str(index) + "-" + path.name))
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".new")
            temp.write_text(updated, encoding="utf-8")
            temp.replace(path)
        receipt["backup"] = str(backup)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))))
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--replace-project-override", action="store_true")
    args = parser.parse_args()
    print(json.dumps(install(args.codex_home, apply=args.apply, replace_project_override=args.replace_project_override), ensure_ascii=False))
