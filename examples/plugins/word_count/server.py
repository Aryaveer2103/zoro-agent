"""A complete Zoro plugin program: an MCP server on standard input and output, no libraries.

It runs in its own sandbox. The folder the person chose is /files; nothing else is reachable.
"""

import json
import sys
from pathlib import Path

ROOT = Path("/files")
TOOL = {
    "name": "count",
    "description": "Count the words and lines of one text file",
    "inputSchema": {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "A file name in the folder"}},
        "required": ["path"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True},
}


def count(path: str) -> str:
    file = (ROOT / path).resolve()
    if not file.is_relative_to(ROOT) or not file.is_file():
        raise ValueError("There is no such file in the folder")
    text = file.read_text(encoding="utf-8", errors="replace")
    return f"{len(text.split())} words, {len(text.splitlines())} lines"


def answer(request: dict) -> dict:
    method = request["method"]
    if method == "initialize":
        return {
            "protocolVersion": request["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "word_count", "version": "1.0.0"},
        }
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        try:
            text, failed = count(request["params"]["arguments"]["path"]), False
        except (ValueError, KeyError, OSError) as error:
            text, failed = str(error), True
        return {"content": [{"type": "text", "text": text}], "isError": failed}
    raise NotImplementedError


for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue  # A notification needs no answer.
    reply = {"jsonrpc": "2.0", "id": request["id"]}
    try:
        reply["result"] = answer(request)
    except NotImplementedError:
        reply["error"] = {"code": -32601, "message": "Method not found"}
    print(json.dumps(reply), flush=True)
