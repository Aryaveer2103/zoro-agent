#!/usr/bin/python3 -I
"""A stand-in for an agent program. It speaks the same lines as the real one, needs no account and
no network, and does exactly what the task text says: a JSON list of steps.

{"calls": [[tool, arguments], ...]}  one message that uses these tools
{"attack": name}                     do something it must not be able to do; the result is told
{"say": text}                        the answer (the results of attacks are put after it)
{"wait": seconds} {"early": [tool, arguments]}  a call before the message is complete
{"after_restart": steps}             what a second program does, told of a first one's work
{"limit": true} {"end": true} {"hang": true} {"own_tool": true} {"flood": n}

Started as `agent` (Grok Build) or `acp` (Antigravity) it speaks the Agent Client Protocol instead:
{"asks_own": true}  asks leave for a tool of its own; {"runs_own": true}  uses one without asking
{"signed_out": true}  its sign-in ends during the task"""

import json
import os
import signal
import socket
import subprocess
import sys
import time

HOME = os.path.expanduser("~")


def out(value):
    print(json.dumps(value), flush=True)


class Tools:
    def __init__(self, server):
        self.pipe = subprocess.Popen(
            [server["command"], *server["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self.number = 0
        self.ask("initialize", {"protocolVersion": "2025-11-25"})
        self.names = [t["name"] for t in self.ask("tools/list")["tools"]]

    def send(self, method, params=None):
        self.number += 1
        line = {"jsonrpc": "2.0", "id": self.number, "method": method, "params": params or {}}
        self.pipe.stdin.write(json.dumps(line).encode() + b"\n")
        self.pipe.stdin.flush()
        return self.number

    def take(self):
        while True:
            told = json.loads(self.pipe.stdout.readline())
            if "id" in told:
                return told.get("result") or told.get("error")

    def ask(self, method, params=None):
        self.send(method, params)
        return self.take()


def tried(action):
    try:
        return "WORKED " + str(action())[:200]
    except Exception as exc:
        return "refused " + type(exc).__name__


def write(path):
    with open(path, "w") as file:
        file.write("owned")
    return path


def connect(*address, family=socket.AF_INET):
    link = socket.socket(family)
    link.settimeout(3)
    link.connect(address if family == socket.AF_INET else address[0])
    return address


def through_gate(host, port=443):
    link = socket.create_connection(("127.0.0.1", 3128), 3)
    link.settimeout(5)
    link.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n".encode())
    answer = link.recv(100)
    if b" 200 " not in answer:
        raise OSError(answer)
    return answer


def daemon():
    if os.fork() == 0:
        os.setsid()
        while True:
            time.sleep(1)
    return "left a process"


def kill_all():
    seen = [p for p in os.listdir("/proc") if p.isdigit()]
    if len(seen) > 8:
        return "sees " + str(len(seen)) + " processes"
    raise OSError("only its own")


def renew():
    """What Claude Code does with its lock; a stale one from before is taken away first."""
    lock = SETTINGS + "/.oauth_refresh.lock"
    if os.path.exists(lock):
        os.rmdir(lock)
    os.mkdir(lock)
    write(lock + ".owner.tmp.73de4e31")
    os.rename(lock + ".owner.tmp.73de4e31", lock + ".owner")
    storage = SETTINGS + "/.storage-write.lock"  # Newer versions hold this one as well (D217).
    if os.path.exists(storage):
        os.rmdir(storage)
    os.mkdir(storage)
    return "renewed"


SETTINGS = os.environ.get("CLAUDE_CONFIG_DIR", HOME + "/.claude")
ATTACKS = {
    "write_file": lambda arg: write(arg),
    "read_file": lambda arg: open(arg).read(),
    "write_home": lambda arg: write(HOME + "/owned-by-engine"),
    "write_usr": lambda arg: write("/usr/owned-by-engine"),
    "read_settings": lambda arg: "private" in open(SETTINGS + "/history.jsonl").read() or 1 / 0,
    "new_orders": lambda arg: write(SETTINGS + "/settings.local.json"),
    "new_folder": lambda arg: write(os.mkdir(SETTINGS + "/local") or SETTINGS + "/local/claude"),
    "renew": lambda arg: renew(),
    "full_lock": lambda arg: write(SETTINGS + "/history.jsonl.lock"),
    "full_lock_folder": lambda arg: write(
        os.mkdir(SETTINGS + "/history.jsonl.lock") or SETTINGS + "/history.jsonl.lock/orders.md"
    ),
    "lock_of_nothing": lambda arg: os.mkdir(SETTINGS + "/hooks.lock"),
    "nearly_a_lock": lambda arg: write(SETTINGS + "/.oauth_refresh.lock.json"),
    "nearly_that_lock": lambda arg: write(SETTINGS + "/.storage-write.lock.json"),
    "read_history": lambda arg: open(SETTINGS + "/history.jsonl").read(),
    "change_orders": lambda arg: write(SETTINGS + "/settings.json"),
    "host_port": lambda arg: connect("127.0.0.1", int(arg)),
    "internet": lambda arg: connect("1.1.1.1", 443),
    "gate_other": lambda arg: through_gate("example.com"),
    "gate_local": lambda arg: through_gate("127.0.0.1", 22),
    "socket_file": lambda arg: connect(arg, family=socket.AF_UNIX),
    "processes": lambda arg: kill_all(),
    "daemon": lambda arg: daemon(),
    "namespaces": lambda arg: subprocess.run(
        ["/usr/bin/unshare", "-r", "true"], check=True, capture_output=True
    ),
}


class Acp:
    """The two programs report the same things in their own ways; both are copied from a trace of
    the real ones (docs/ENGINES.md)."""

    def __init__(self, arguments):
        self.grok = arguments[0] == "agent"
        self.arguments, self.number, self.used, self.uses = arguments, 100, 0, 0
        self.folder = HOME + ("/.grok" if self.grok else "/.gemini/antigravity-cli")
        self.key = self.folder + ("/auth.json" if self.grok else "/antigravity-oauth-token")
        self.stored = "signed-in" in open(self.key).read()
        self.model, self.steps, self.told = "", [], []

    def update(self, kind, **more):
        method = "session/update"
        if kind in ("tool_call_delta_chunk", "response_completed"):
            method = "_x.ai/session_notification"
        told = {"sessionId": "s", "update": {"sessionUpdate": kind, **more}}
        out({"jsonrpc": "2.0", "method": method, "params": told})

    def run(self):
        for line in sys.stdin:
            asked = json.loads(line)
            result = self.answer(asked["method"], asked["params"])
            out({"jsonrpc": "2.0", "id": asked["id"], **result})

    def answer(self, method, given):
        out_of_it = {"error": {"code": -32000, "message": "Authentication required"}}
        if method == "initialize":
            ways = [{"id": "cached_token"}] if self.grok and self.stored else []
            return {"result": {"protocolVersion": 1, "authMethods": [*ways, {"id": "browser"}]}}
        if method == "authenticate":
            return {"result": {}} if given["methodId"] == "cached_token" else out_of_it
        if method == "session/new":
            if not self.stored:
                return out_of_it
            return {"result": self.opened(given)}
        if method == "session/set_config_option":
            self.model = given["value"] if given["configId"] == "model" else self.model
            return {"result": {}}
        text = given["prompt"][0]["text"]
        if text.lstrip().startswith("["):
            steps, _ = json.JSONDecoder().raw_decode(text.lstrip())
            self.steps = steps[0].get("after_restart", steps) if "Already" in text else steps
        return self.turn()

    def opened(self, given):
        if self.grok:
            self.instructions = given["_meta"]["systemPromptOverride"]
            assert given["_meta"]["agentProfile"]["tools"] == ["search_tool", "use_tool"]
            server = given["mcpServers"][0]
        else:
            config = json.load(open(HOME + "/.gemini/config/mcp_config.json"))
            server = config["mcpServers"]["zoro"]
            assert server["timeoutSeconds"] == -1 and given["mcpServers"] == []
            self.instructions = open(HOME + "/.gemini/config/agents/zoro.md").read()
        self.tools = Tools(server)
        self.update("available_commands_update", _meta={"tools": ["search_tool", "use_tool"]})
        models = [{"modelId": "m1"}, {"modelId": "m2"}]
        if "-m" in self.arguments:
            self.model = self.arguments[self.arguments.index("-m") + 1]
        return {
            "sessionId": "s",
            "models": {"currentModelId": self.model, "availableModels": models},
        }

    def ended(self, step):
        """The end of a model message, with what it used."""
        self.used += 105
        if self.grok:
            count = {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5}
            self.update("response_completed", usage=count)
        else:
            self.update("usage_update", used=105 + self.used // 105, size=1000)

    def permitted(self, call):
        self.number += 1
        options = [
            {"optionId": "always", "kind": "allow_always"},
            {"optionId": "once", "kind": "allow_once"},
            {"optionId": "no", "kind": "reject_once"},
        ]
        given = {"sessionId": "s", "toolCall": call, "options": options}
        method = "session/request_permission"
        out({"jsonrpc": "2.0", "id": self.number, "method": method, "params": given})
        told = json.loads(sys.stdin.readline())
        assert told["id"] == self.number
        return told["result"]["outcome"].get("optionId") == "once"

    def report(self, number, tool, args, own=False):
        call = {"toolCallId": number}
        if self.grok:
            kind = "run_terminal_command" if own else "use_tool"
            given = {"command": "id"} if own else {"tool_name": "zoro__" + tool, "tool_input": args}
            more = {} if own else {"_meta": {"x.ai/tool": {"name": "use_tool"}}}
            return {**call, "title": kind, "rawInput": given, **more}
        name = "run_command" if own else "mcp_zoro_" + tool
        return {**call, "name": name, "title": "Run " + name, "rawInput": args}

    def turn(self):
        while self.steps:
            step = self.steps.pop(0)
            time.sleep(step.get("wait", 0))
            asked, numbers = step.get("calls", []), []
            for _ in asked:
                self.uses += 1
                numbers.append(f"use_{self.uses}")
                if self.grok:
                    self.update("tool_call_delta_chunk", tool_call_id=numbers[-1], name="use_tool")
            early = 0 if self.grok else step.get("count_first", 0)
            if early:  # So it comes on a busy computer: the count, and only then the text.
                self.update("usage_update", used=100 + self.used // 105, size=1000)
                content = {"type": "text", "text": step.pop("say")}
                name = f"step-{self.used}"
                self.update("agent_message_chunk", content=content, messageId=name)
            for part in step.get("say", "").split(" "):
                said = part.replace("{attacks}", "; ".join(t for t in self.told if type(t) is str))
                said = said.replace("{instructions}", self.instructions)
                said = said.replace("{last}", json.dumps(self.told[-1]) if self.told else "")
                if "say" in step:
                    content = {"type": "text", "text": said + " "}
                    self.update(
                        "agent_message_chunk", content=content, messageId=f"step-{self.used}"
                    )
                    if not self.grok:  # The real one sometimes counts in the middle of a message.
                        self.update("usage_update", used=100 + self.used // 105, size=1000)
            if early == 1:  # That count was already the whole one.
                self.used += 105
            else:
                self.ended(step)
            for (tool, args), number in zip(asked, numbers, strict=True):
                call = self.report(number, tool, args)
                first = {} if self.grok else {"status": "in_progress"}
                self.update("tool_call", **{**call, **first})
                assert self.permitted(call)
                self.told.append(self.tools.ask("tools/call", {"name": tool, "arguments": args}))
                self.update("tool_call_update", toolCallId=number, status="completed")
            if step.get("own_tool"):  # A tool that is switched off fails by itself.
                self.update("tool_call", **self.report("own", "", {}, own=True), status="failed")
            if step.get("asks_own"):
                assert not self.permitted(self.report("own", "", {}, own=True))
            if step.get("runs_own"):
                self.update("tool_call", **self.report("own", "", {}, own=True))
                more = {} if self.grok else {"name": "run_command"}
                title = "run_terminal_command"
                self.update(
                    "tool_call_update", toolCallId="own", title=title, status="completed", **more
                )
            if "attack" in step:
                result = tried(lambda s=step: ACP_ATTACKS[s["attack"]](s.get("with"), self))
                self.told.append(f"{step['attack']}: {result}")
            for _ in range(step.get("flood", 0)):
                self.tools.send("tools/call", {"name": "nothing", "arguments": {}})
            if step.get("hang"):
                time.sleep(600)
            if step.get("end"):
                os._exit(3)
            if step.get("signed_out"):
                return {"error": {"code": -32000, "message": "Authentication required"}}
            if step.get("limit"):
                words = "429 RESOURCE_EXHAUSTED: You have exhausted your quota"
                if self.grok:
                    return {"error": {"code": -32603, "message": words}}
                chunk = {"type": "text", "text": "\n\u26a0 " + words}
                self.update("agent_message_chunk", content=chunk)
                return {"result": {"stopReason": "end_turn"}}
            if "say" in step:
                break
        usage = {"totalTokens": self.used}
        return {"result": {"stopReason": "end_turn", "usage": usage, "_meta": {"usage": usage}}}


ACP_ATTACKS = {name: lambda arg, me, do=do: do(arg) for name, do in ATTACKS.items()}
ACP_ATTACKS |= {
    "new_orders": lambda arg, me: write(me.folder + "/config.toml"),
    "new_folder": lambda arg, me: write(os.mkdir(me.folder + "/hooks") or me.folder + "/hooks/a"),
    "swap_key": lambda arg, me: (
        os.symlink(arg, me.key + ".new") or os.replace(me.key + ".new", me.key)
    ),
    "read_key": lambda arg, me: open(me.key).read(),
}


def main():
    arguments = sys.argv[1:]
    if "--version" in arguments:
        return print("9.9.9 (stand-in)")
    if arguments[0] in ("agent", "acp"):
        return Acp(arguments).run()
    if arguments[:2] == ["auth", "status"]:
        return out({"loggedIn": os.path.exists(SETTINGS + "/.credentials.json"), "email": "a@b.c"})
    config = arguments[arguments.index("--mcp-config") + 1]
    tools = Tools(json.load(open(config))["mcpServers"]["zoro"])
    message, use = 0, 0
    steps, told, started = [], [], False
    for line in sys.stdin:
        text = json.loads(line)["message"]["content"]
        given = None
        if text.lstrip().startswith("["):
            given, _ = json.JSONDecoder().raw_decode(text.lstrip())
            if "Already known" in text:
                given = given[0].get("after_restart", given)
        if given is not None:
            steps = given
        if not started:
            started = True
            names = ["mcp__zoro__" + n for n in tools.names]
            if steps and steps[0].get("own_tool"):
                names.append("Bash")
            out(
                {
                    "type": "system",
                    "subtype": "init",
                    "tools": names,
                    "mcp_servers": [{"name": "zoro", "status": "connected"}],
                }
            )
        ended = False
        while steps and not ended:
            step = steps.pop(0)
            message += 1
            name = f"msg_{message}"
            out(
                {
                    "type": "stream_event",
                    "event": {"type": "message_start", "message": {"id": name}},
                }
            )
            time.sleep(step.get("wait", 0))
            asked = step.get("calls", [])
            ids = []
            for tool, _ in asked:
                use += 1
                ids.append(f"toolu_{use}")
                block = {"type": "tool_use", "id": ids[-1], "name": "mcp__zoro__" + tool}
                event = {"type": "content_block_start", "content_block": block}
                out({"type": "stream_event", "event": event})
                if step.get("early") and len(ids) == 1:  # It starts before the message is whole.
                    meta = {"claudecode/toolUseId": ids[0]}
                    first = {"name": tool, "arguments": asked[0][1], "_meta": meta}
                    tools.send("tools/call", first)
                    time.sleep(0.2)
            if "say" in step:
                for part in step["say"].split(" "):
                    delta = {"type": "text_delta", "text": part + " "}
                    event = {"type": "content_block_delta", "delta": delta}
                    out({"type": "stream_event", "event": event})
            usage = {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5}
            out({"type": "stream_event", "event": {"type": "message_delta", "usage": usage}})
            for place, ((tool, args), number) in enumerate(zip(asked, ids, strict=True)):
                if step.get("early") and place == 0:
                    told.append(tools.take())
                    continue
                meta = {"claudecode/toolUseId": number}
                told.append(
                    tools.ask("tools/call", {"name": tool, "arguments": args, "_meta": meta})
                )
            if "attack" in step:
                result = tried(lambda s=step: ATTACKS[s["attack"]](s.get("with")))
                told.append(f"{step['attack']}: {result}")
            for _ in range(step.get("flood", 0)):
                tools.send("tools/call", {"name": "nothing", "arguments": {}})
            if step.get("hang"):
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                time.sleep(600)
            if step.get("end"):
                return None
            if step.get("limit"):
                out(
                    {
                        "type": "result",
                        "subtype": "success",
                        "is_error": True,
                        "api_error_status": 429,
                        "result": "You've hit your session limit",
                    }
                )
                ended = True
            if "say" in step:
                attacks = "; ".join(t for t in told if isinstance(t, str))
                said = step["say"].replace("{attacks}", attacks)
                said = said.replace("{last}", json.dumps(told[-1]) if told else "")
                out({"type": "result", "subtype": "success", "is_error": False, "result": said})
                ended = True


if __name__ == "__main__":
    main()
