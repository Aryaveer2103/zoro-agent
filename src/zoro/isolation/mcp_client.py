"""Standalone bounded MCP stdio client; executed ONLY inside the isolation boundary."""

import json
import subprocess
import sys
from typing import Any

BOUND = 65536


def receive(process: subprocess.Popen[bytes], expected: int) -> dict[str, Any]:
    assert process.stdout is not None
    total = 0
    for _ in range(32):
        line = process.stdout.readline(BOUND + 1)
        total += len(line)
        if not line.endswith(b"\n") or total > BOUND:
            raise ValueError("MCP output limit")
        message = json.loads(line)
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise ValueError("Invalid JSON-RPC")
        if "method" in message:
            # No roots/list, sampling, elicitation, OAuth or tool callback authority.
            if "id" in message:
                raise ValueError("MCP server requested client authority")
            continue
        if message.get("id") != expected or "error" in message:
            raise ValueError("MCP correlation/error")
        result = message.get("result")
        if not isinstance(result, dict):
            raise ValueError("Invalid MCP result")
        return result
    raise ValueError("Too many MCP notifications")


def main() -> None:
    process = None
    try:
        raw = sys.stdin.buffer.read(32769)
        if len(raw) > 32768:
            raise ValueError("Input limit")
        request = json.loads(raw)
        argv = request["server_argv"]
        if not isinstance(argv, list) or not argv or not argv[0].startswith("/"):
            raise ValueError("Invalid server argv")
        process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr.buffer,
            close_fds=True,
        )
        assert process.stdin is not None

        def send(value: dict[str, Any]) -> None:
            assert process is not None and process.stdin is not None
            process.stdin.write(json.dumps(value).encode() + b"\n")
            process.stdin.flush()

        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "zoro-isolated", "version": "0.9"},
                },
            }
        )
        initialized = receive(process, 1)
        if initialized.get("protocolVersion") != "2025-06-18":
            raise ValueError("Unsupported MCP protocol")
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": request["tool"], "arguments": request["arguments"]},
            }
        )
        result = receive(process, 2)
        text = json.dumps(result)
        if len(text.encode()) > BOUND:
            raise ValueError("Result limit")
        print(text)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        print("mcp_exchange_refused", file=sys.stderr)
        raise SystemExit(125) from None
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
        # PID namespace/cgroup teardown also kills any detached server descendants.


if __name__ == "__main__":
    main()
