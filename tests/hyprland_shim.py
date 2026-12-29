"""Test only: lets a nested Hyprland start inside the private Sway of private_desktop.py.

Hyprland asks its parent for version 6 of `xdg_wm_base`; Sway 1.12 has version 5 and ends the
connection. Version 6 only adds one optional window state, so this relay asks for 5. It listens in
the private runtime folder and knows no other session."""

import os
import socket
import struct
import sys
import threading

_NAME = struct.pack("=I", 12) + b"xdg_wm_base\0"
ASKED, OFFERED = _NAME + struct.pack("=I", 6), _NAME + struct.pack("=I", 5)


def pump(source: socket.socket, target: socket.socket, lower: bool) -> None:
    try:
        while True:
            data, files, _, _ = socket.recv_fds(source, 1 << 16, 64)
            if not data:
                break
            if lower:
                data = data.replace(ASKED, OFFERED)
            sent = socket.send_fds(target, [data], files) if files else target.send(data)
            for file in files:
                os.close(file)
            target.sendall(data[sent:])
    except OSError:
        pass
    for end in (source, target):
        try:
            end.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def main(parent: str, own: str) -> None:
    server = socket.socket(socket.AF_UNIX)
    server.bind(own)
    server.listen(8)
    while True:
        client, _ = server.accept()
        real = socket.socket(socket.AF_UNIX)
        real.connect(parent)
        for ends in ((client, real, True), (real, client, False)):
            threading.Thread(target=pump, args=ends, daemon=True).start()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
