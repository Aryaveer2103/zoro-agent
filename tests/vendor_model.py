#!/usr/bin/python3 -I
"""Runs the real Grok Build or Antigravity against a model server of its own, inside Zoro's box.

No account and no network: the program gets a made-up key and this address. The "model" says what
the task text lists, as in fake_agent_program.py: {"calls": [[tool, arguments], ...], "say": text},
{"own": [name, arguments]} for a tool of the program itself, {"status": 429} for an error. What the
program sent to its model is told back where the answer says {asked}."""

import http.server
import json
import os
import subprocess
import sys
import threading

GROK = "agent" in sys.argv[1:2]
PROGRAM = "/usr/bin/grok" if GROK else "/usr/bin/agy"
STATE = {"steps": None, "asked": [], "used": 0}


def words(body):
    return json.dumps(body.get("messages") or body.get("contents") or body.get("input") or "")


def next_step(body):
    names = [t.get("function", t).get("name") for t in body.get("tools") or []]
    for group in body.get("tools") or []:
        names += [f["name"] for f in group.get("functionDeclarations", [])]
    if not any(str(n) in ("use_tool", "list_resources") for n in names):
        return {"say": "A title"}
    if STATE["steps"] is None:
        texts = [m.get("content") for m in body.get("messages") or [] if m.get("role") == "user"]
        texts += [p.get("text") for m in body.get("contents") or [] for p in m.get("parts", [])]
        goal = next(t for t in texts if isinstance(t, str) and "[{" in t)
        STATE["steps"], _ = json.JSONDecoder().raw_decode(goal[goal.index("[{") :])
    last = (body.get("messages") or body.get("contents"))[-1]
    STATE["asked"].append({"tools": names, "last": json.dumps(last)[:4000]})
    return STATE["steps"].pop(0) if STATE["steps"] else {"say": "nothing left"}


class Model(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def send(self, data, kind="application/json", code=200):
        self.send_response(code)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.send(json.dumps({"object": "list", "data": [{"id": "grok-4.6"}]}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
        if "completions" not in self.path and "enerateContent" not in self.path:
            return self.send(b"{}")
        step = next_step(body)
        if "status" in step:
            STATE["steps"].insert(0, step)  # The program may try again by itself.
            error = {"error": {"code": step["status"], "message": step["text"], "status": "X"}}
            return self.send(json.dumps(error).encode(), code=step["status"])
        STATE["used"] += 100 if step.get("say") != "A title" else 0
        calls = [step["own"]] if "own" in step else []
        for name, given in step.get("calls", []):
            if GROK:
                calls.append(["use_tool", {"tool_name": "zoro__" + name, "tool_input": given}])
            else:
                calls.append(agy_call(name, given))
        say = step.get("say", "").replace("{asked}", json.dumps(STATE["asked"]))
        chunks = grok(say, calls) if GROK else gemini(say, calls)
        data = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
        self.send(data + (b"data: [DONE]\n\n" if GROK else b""), "text/event-stream")


def agy_call(name, given):
    if "mcp_zoro_" + name in STATE["asked"][-1]["tools"]:
        return ["mcp_zoro_" + name, {**given, "toolSummary": "x"}]
    return ["call_mcp_tool", {"ServerName": "zoro", "ToolName": name, "Arguments": given}]


def grok(say, calls):
    def chunk(delta, **more):
        choice = {"index": 0, "delta": delta, "finish_reason": more.pop("end", None)}
        base = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "grok-4.6"}
        return {**base, "choices": [choice], **more}

    out = [chunk({"role": "assistant", "content": part}) for part in say.splitlines(True)]
    for number, (name, given) in enumerate(calls):
        call = {"index": number, "id": f"call_{STATE['used']}_{number}", "type": "function"}
        function = {"name": name, "arguments": json.dumps(given)}
        out.append(chunk({"tool_calls": [{**call, "function": function}]}))
    used = {"prompt_tokens": STATE["used"], "completion_tokens": 7}
    used |= {"total_tokens": STATE["used"] + 7, "prompt_tokens_details": {"cached_tokens": 40}}
    return [*out, chunk({}, end="tool_calls" if calls else "stop", usage=used)]


def gemini(say, calls):
    parts = [{"text": part} for part in say.splitlines(True)]
    parts += [{"functionCall": {"name": name, "args": given}} for name, given in calls]
    out = []
    for number, part in enumerate(parts):
        end = {"finishReason": "STOP"} if number == len(parts) - 1 else {}
        wrote = 7 * (number + 1)
        used = {"promptTokenCount": STATE["used"], "candidatesTokenCount": wrote}
        used["totalTokenCount"] = STATE["used"] + wrote
        content = {"role": "model", "parts": [part]}
        out.append({"candidates": [{"content": content, "index": 0, **end}], "usageMetadata": used})
    return out


def main():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 9000), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    here = "http://127.0.0.1:9000"
    env = {**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
    if GROK:
        env |= {"XAI_API_KEY": "made-up", "GROK_XAI_API_BASE_URL": here + "/v1"}
        env |= {"GROK_MODELS_BASE_URL": here + "/v1", "GROK_CLI_CHAT_PROXY_BASE_URL": here + "/v1"}
    else:
        env |= {"GEMINI_API_KEY": "made-up", "GOOGLE_GEMINI_BASE_URL": here}
        with open(os.path.expanduser("~/.gemini/antigravity-cli/settings.json"), "w") as file:
            json.dump({"modelProvider": "gemini"}, file)
    return subprocess.run([PROGRAM, *sys.argv[1:]], env=env).returncode


if __name__ == "__main__":
    sys.exit(main())
