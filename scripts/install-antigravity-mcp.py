"""Register the local Conductor runtime in Antigravity's global mcp_config.json."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conductor.mcp_manager import install_mcp_host


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config-home",
        type=Path,
        default=Path(os.environ.get("ANTIGRAVITY_CONFIG_HOME", str(Path.home() / ".gemini" / "config"))),
        help="Antigravity global config directory containing mcp_config.json",
    )
    parser.add_argument("--apply", action="store_true", help="Write changes after backing up existing config")
    args = parser.parse_args()
    homes = (
        Path(os.environ.get("CURSOR_HOME", str(Path.home() / ".cursor"))),
        Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))),
        args.config_home,
    )
    receipt = install_mcp_host("antigravity", apply=args.apply, homes=homes, executable=str(Path(sys.executable).resolve()))
    print(json.dumps(receipt, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
