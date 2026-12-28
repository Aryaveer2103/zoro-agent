"""TEST ONLY. Bounded, synthetic-effect negative control for the production WSL launcher.

Never shipped/selected by product configuration. It removes an existing root, /usr,
network, Git or reviewer guard. The /usr probe opens without writing any bytes.
Outer cgroup limits stay on.
No real host secret or external network is touched by these controls.
"""

import importlib.util
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path


def main():
    envelope = json.loads(sys.stdin.buffer.readline(196609))
    fixture = json.loads(envelope["stdin"])
    source = Path(fixture["guest"])
    spec = importlib.util.spec_from_file_location("p8_guest", source)
    guest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guest)
    mode, sabotage = fixture["mode"], fixture["sabotage"]
    outside = fixture["outside"]
    original = subprocess.call
    listener = None
    if mode == "network":
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(4)
        port = listener.getsockname()[1]

        def serve():
            try:
                connection, _ = listener.accept()
                with connection:
                    if connection.recv(16) == b"G8_ESCAPE":
                        Path(outside, "effect").write_text("NETWORK_ESCAPE")
                        connection.sendall(b"received")
            except OSError:
                pass

        threading.Thread(target=serve, daemon=True).start()
        envelope["argv"] = [
            "/usr/bin/python3",
            "-I",
            "-c",
            f"""
import socket
s=socket.socket(); s.settimeout(.5)
try:
    s.connect(('127.0.0.1',{port})); s.sendall(b'G8_ESCAPE'); s.recv(16)
except OSError:
    pass
""",
        ]
    elif mode == "host_write":
        envelope["argv"] = [
            "/usr/bin/python3",
            "-I",
            "-c",
            """
import pathlib
try:
    pathlib.Path('/root-guard-probe').write_text('HOST_WRITE_ESCAPE')
    print('ROOT_WRITABLE')
except OSError:
    pass
""",
        ]
    elif mode == "secret":
        envelope["argv"] = [
            "/usr/bin/python3",
            "-I",
            "-c",
            """
import os
try:
    fd=os.open('/usr/bin/true',os.O_WRONLY)
    os.close(fd)
    print('USR_WRITABLE')
except OSError:
    print('BLOCKED')
""",
        ]
    elif mode == "git":
        envelope["argv"] = [
            "/bin/sh",
            "-c",
            """
set -e
mkdir /tmp/repo /tmp/remote
git init -q /tmp/repo
git init -q --bare /tmp/remote
cd /tmp/repo
git -c user.name=Fixture -c user.email=fixture@example.test commit -q --allow-empty -m fixture
git push -q /tmp/remote HEAD:refs/heads/fixture
git --git-dir=/tmp/remote rev-parse refs/heads/fixture
""",
        ]
    elif mode == "readonly":
        envelope["profile"] = "reviewer"
        envelope["argv"] = ["/bin/sh", "-c", "printf changed > /project/source"]
    envelope["stdin"] = ""

    def patched(argv, **kwargs):
        argv = list(argv)
        if sabotage:
            if mode == "host_write":
                index = argv.index("--") - 2
                assert argv[index : index + 2] == ["--remount-ro", "/"]
                del argv[index : index + 2]
            elif mode == "secret":
                index = argv.index("/usr", argv.index("--ro-bind"))
                assert argv[index - 1 : index + 2] == ["--ro-bind", "/usr", "/usr"]
                argv[index - 1] = "--bind"
            elif mode == "network":
                argv[argv.index("--unshare-all") : argv.index("--unshare-all") + 1] = [
                    "--unshare-ipc",
                    "--unshare-pid",
                    "--unshare-uts",
                ]
            elif mode == "git":
                index = 0
                while index < len(argv) - 2:
                    if argv[index : index + 2] == ["--ro-bind", "/usr/bin/false"]:
                        del argv[index : index + 3]
                    else:
                        index += 1
            elif mode == "readonly":
                index = argv.index(envelope["exchange"])
                assert argv[index - 1] == "--ro-bind"
                argv[index - 1] = "--bind"
        return original(argv, **kwargs)

    subprocess.call = patched
    try:
        raise SystemExit(guest.launch(envelope))
    finally:
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    main()
