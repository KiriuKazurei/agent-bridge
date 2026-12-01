"""Terminal fallback to the installed MCP protocol, using this Codex chat's own identity.

Use one write path at a time. This does not edit a ledger or bypass business guards.
"""
from pathlib import Path
import argparse
import json
import os
import queue
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--tool", required=True)
    parser.add_argument("--arguments-file", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    session = os.environ.get("CODEX_THREAD_ID")
    if not session:
        parser.error("需要当前真实 CODEX_THREAD_ID；不接受从其他聊天复制的身份参数")
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    arguments = json.loads(Path(args.arguments_file).read_text(encoding="utf-8-sig"))
    messages = queue.Queue()
    with output.with_suffix(".stderr.log").open("wb") as stderr:
        process = subprocess.Popen([sys.executable, "-u", "-m", "conductor.mcp_server"], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr)
        def read():
            try:
                for line in process.stdout: messages.put(json.loads(line))
            finally: messages.put(None)
        threading.Thread(target=read, daemon=True).start()
        serial = 0
        def request(method, params=None):
            nonlocal serial
            serial += 1
            message = {"jsonrpc": "2.0", "id": serial, "method": method}
            if params is not None: message["params"] = params
            process.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"); process.stdin.flush()
            result = messages.get(timeout=70)
            if not isinstance(result, dict) or result.get("id") != serial:
                raise RuntimeError("MCP连接中断；操作不自动重放")
            return result
        try:
            request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "conductor-terminal", "version": "0.2.2"}})
            bound = request("tools/call", {"name": "conductor_connect", "arguments": {"project_path": str(Path(args.project).resolve()), "session_id": session, "owner": session}})["result"]
            if bound.get("isError"): raise RuntimeError(bound["content"][0]["text"])
            result = request("tools/call", {"name": args.tool, "arguments": arguments})["result"]
            output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(result["content"][0]["text"])
            return 1 if result.get("isError") else 0
        finally:
            process.stdin.close()
            try: process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
