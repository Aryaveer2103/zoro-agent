"""Runs inside the engine's sandbox, with the system's Python and nothing of Zoro's.

    guest.py run PORT PROGRAM...   start the program; its web traffic goes to Zoro's gate
    guest.py tools                 the program's connection to Zoro's tools

The sandbox has no network at all. Its only two ways out are the sockets in /zoro: `net.sock`, where
Zoro's gate connects to the vendor's own hosts and no other, and `tools.sock`."""

import os
import signal
import socket
import subprocess
import sys
import threading


def link(a: socket.socket, b: socket.socket) -> None:
    def copy(source: socket.socket, target: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        try:
            target.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    other = threading.Thread(target=copy, args=(b, a), daemon=True)
    other.start()
    copy(a, b)
    other.join()
    a.close()
    b.close()


def outside(name: str) -> socket.socket:
    if sys.platform == "win32":
        raise OSError("Linux only")
    out = socket.socket(socket.AF_UNIX)
    out.connect(f"/zoro/{name}.sock")
    return out


def gate(server: socket.socket) -> None:
    while True:
        inside, _ = server.accept()
        try:
            out = outside("net")
        except OSError:
            inside.close()
            continue
        threading.Thread(target=link, args=(inside, out), daemon=True).start()


def run(port: int, command: list[str]) -> int:
    server = socket.create_server(("127.0.0.1", port), backlog=64)
    threading.Thread(target=gate, args=(server,), daemon=True).start()
    program = subprocess.Popen(command)
    signal.signal(signal.SIGTERM, lambda *_: program.terminate())
    return program.wait()


def tools() -> int:
    out = outside("tools")

    def back() -> None:
        while data := out.recv(65536):
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        os._exit(0)

    threading.Thread(target=back, daemon=True).start()
    while data := os.read(0, 65536):
        out.sendall(data)
    return 0


if __name__ == "__main__":
    sys.exit(run(int(sys.argv[2]), sys.argv[3:]) if sys.argv[1] == "run" else tools())
