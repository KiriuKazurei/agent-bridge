"""CLI helper to deploy or inspect Agent Bridge MCP across Antigravity, Cursor, Codex, and Claude Code."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conductor.mcp_deploy import install_mcp_host, mcp_status, probe_mcp_server, uninstall_mcp_host


def main() -> None:
    parser = argparse.ArgumentParser(description="一键部署 / 检测 Agent Bridge MCP")
    parser.add_argument("action", choices=["status", "install", "uninstall", "probe"], default="status", nargs="?")
    parser.add_argument("--host", default="all", help="antigravity / cursor / codex / claude / all")
    args = parser.parse_args()

    if args.action == "status":
        out = mcp_status()
    elif args.action == "install":
        out = install_mcp_host(args.host)
    elif args.action == "uninstall":
        out = uninstall_mcp_host(args.host)
    else:
        out = probe_mcp_server()
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
