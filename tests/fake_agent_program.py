#!/usr/bin/python3 -I
"""A stand-in for an agent program. It speaks the same lines as the real one, needs no account and
no network, and does exactly what the task text says: a JSON list of steps.

{"calls": [[tool, arguments], ...]}  one message that uses these tools
{"attack": name}                     do something it must not be able to do; the result is told
{"say": text}                        the answer (the results of attacks are put after it)
{"wait": seconds} {"early": [tool, arguments]}  a call before the message is complete
{"after_restart": steps}             what a second program does, told of a first one's work
{"limit": true} {"end": true} {"hang": true} {"own_tool": true} {"flood": n}"""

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
    def __init__(self, config):
        server = json.load(open(config))["mcpServers"]["zoro"]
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


def main():
    arguments = sys.argv[1:]
    if "--version" in arguments:
        return print("9.9.9 (stand-in)")
    if arguments[:2] == ["auth", "status"]:
        return out({"loggedIn": os.path.exists(SETTINGS + "/.credentials.json"), "email": "a@b.c"})
    tools = Tools(arguments[arguments.index("--mcp-config") + 1])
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
