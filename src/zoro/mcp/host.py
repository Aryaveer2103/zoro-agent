"""Runs first inside an MCP server's sandbox, then becomes the server. Standard library only.

The first line on stdin carries the server's program and environment, so a secret is never on a
command line. It is read byte by byte: everything after it belongs to the server.
"""

import json
import os
import sys


def main() -> None:
    line = bytearray()
    while not line.endswith(b"\n"):
        byte = os.read(0, 1)
        if not byte or len(line) > 200_000:
            raise SystemExit(125)
        line += byte
    setup = json.loads(line)
    sys.path.insert(0, "/run/zoro")
    import launcher  # type: ignore[import-not-found]  # zoro.isolation.guest, mounted here.

    launcher.restrict_workload_sockets()
    environment = {**os.environ, **setup["environment"]}
    if setup["network"]:
        launcher.__file__ = "/run/launcher.py"
        launcher.start_relay({"network": {"allow": ["granted"]}}, slots=setup["slots"])
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            environment[name] = "http://127.0.0.1:18080"
        environment["NODE_USE_ENV_PROXY"] = "1"  # Node 24 and later honour it.
    argv = setup["argv"]
    os.execvpe(argv[0], argv, environment)


if __name__ == "__main__":
    main()
