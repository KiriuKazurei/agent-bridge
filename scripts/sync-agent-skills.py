"""Export the maintained bridge contract into two portable skill bundles."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conductor.models import load_schema


def exported_files() -> dict[Path, str]:
    protocol = (ROOT / "docs/AGENT_PROTOCOL.md").read_text(encoding="utf-8")
    files = {}
    for name in ("conductor-parent", "conductor-worker"):
        folder = ROOT / "skills" / name / "references"
        files[folder / "protocol.md"] = protocol
        for schema in ("task_envelope", "delivery"):
            files[folder / (schema.replace("_", "-") + ".schema.json")] = json.dumps(
                load_schema(schema + ".json"), ensure_ascii=False, indent=2
            ) + "\n"
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Report drift without changing files")
    args = parser.parse_args()
    drift = []
    for path, value in exported_files().items():
        if not path.is_file() or path.read_text(encoding="utf-8") != value:
            drift.append(path.relative_to(ROOT).as_posix())
            if not args.check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value, encoding="utf-8")
    print(json.dumps({"mode": "check" if args.check else "sync", "changed": drift}, ensure_ascii=False))
    return int(bool(drift) and args.check)


if __name__ == "__main__":
    raise SystemExit(main())
