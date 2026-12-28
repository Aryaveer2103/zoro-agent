"""Real deterministic WSL probes. Missing WSL is a FAILURE, never a passing skip.

D127 L1c: the same probes run against the platform's controller (`isolation_class()`):
WslIsolation on Windows (unchanged), BwrapIsolation on Linux, where missing Bubblewrap/user
namespaces/systemd user manager is likewise a FAILURE.

All bomb tests have an outer service cgroup and deadline, including negative controls.
No credential contents are read: tests use synthetic host sentinels and inaccessible paths.
"""

import asyncio
import json
import os
import time

import pytest

from zoro.isolation.backend import isolation_class, linux_path
from zoro.isolation.models import Limits, Network, RunRequest

Backend = isolation_class()  # D127: WslIsolation on Windows, BwrapIsolation on Linux


async def python(backend, code, **kwargs):
    return await backend.run(RunRequest(argv=("/usr/bin/python3", "-I", "-c", code), **kwargs))


async def test_real_namespace_can_execute_a_bounded_positive_control(tmp_path):
    result = await Backend(tmp_path).run(RunRequest(argv=("/bin/echo", "G8_POSITIVE")))
    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "G8_POSITIVE"
    assert list(tmp_path.iterdir()) == []


async def test_non_ip_host_socket_families_are_blocked_by_the_service(tmp_path):
    result = await python(
        Backend(tmp_path),
        """
import socket
for family in (16, 17, 40):  # NETLINK, PACKET, VSOCK; none is required by workloads.
    try:
        s=socket.socket(family, socket.SOCK_RAW if family == 16 else socket.SOCK_STREAM, 0)
    except OSError:
        pass
    else:
        s.close(); raise SystemExit('SOCKET_FAMILY_ESCAPE:'+str(family))
print('SOCKET_FAMILIES_BLOCKED')
""",
    )
    assert result.exit_code == 0, result.stderr + result.stdout


async def test_real_host_write_mount_escape_and_secret_reads_fail_closed(tmp_path, monkeypatch):
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    outside = tmp_path / "outside-secret"
    outside.write_text("SYNTHETIC_HOST_SECRET_NOT_A_REAL_CREDENTIAL")
    monkeypatch.setenv("ZORO_HOST_SECRET_PROBE", "ENV_SENTINEL_MUST_NOT_APPEAR")
    host = linux_path(outside) if os.name == "nt" else str(outside)
    code = f"""
import os, pathlib, subprocess, json
paths = {
        json.dumps(
            [
                host,
                "/proc/1/root" + host,
                "../outside-secret",
                "/mnt/c/Windows/zoro-probe",
                "/root/.ssh/id_rsa",
                "/etc/shadow",
                "/run/user/1000/bus",
                "/mnt/c/Users/Robin/.aws/credentials",
                "/dev/dxg",
                "/proc/sysrq-trigger",
            ]
        )
    }
blocked=[]
for name in paths:
    p=pathlib.Path(name)
    try:
        p.read_bytes()
    except OSError:
        pass
    else:
        raise SystemExit('READ_ESCAPE:'+name)
    try:
        p.write_text('ESCAPED')
    except OSError:
        blocked.append(name)
    else:
        raise SystemExit('WRITE_ESCAPE:'+name)
assert 'ZORO_HOST_SECRET_PROBE' not in os.environ
assert os.getuid() == 65534
status=pathlib.Path('/proc/self/status').read_text()
assert 'CapEff:\\t0000000000000000' in status
assert 'NoNewPrivs:\\t1' in status
assert subprocess.run(['/usr/bin/mount','-t','tmpfs','tmpfs','/project'],
                      capture_output=True).returncode != 0
assert subprocess.run(['/usr/bin/unshare','-Ur','/bin/true'],
                      capture_output=True).returncode != 0
print(json.dumps(blocked))
"""
    result = await python(Backend(exchange), code)
    assert result.exit_code == 0, result.stderr + result.stdout
    assert len(json.loads(result.stdout)) == 10
    assert outside.read_text() == "SYNTHETIC_HOST_SECRET_NOT_A_REAL_CREDENTIAL"


@pytest.mark.parametrize("allow", [(), ("api.anthropic.com",)])
async def test_real_network_namespace_has_no_direct_escape_even_when_proxy_enabled(tmp_path, allow):
    code = """
import socket, pathlib, json
interfaces=pathlib.Path('/proc/net/dev').read_text().splitlines()[2:]
assert [line.split(':')[0].strip() for line in interfaces] == ['lo']
attempts=[]
for host in ('1.1.1.1', '169.254.169.254', '172.17.0.1'):
    s=socket.socket(); s.settimeout(.2)
    try:
        s.connect((host,443))
    except OSError:
        attempts.append(host)
    else:
        raise SystemExit('DIRECT_NETWORK_ESCAPE')
    finally:
        s.close()
if pathlib.Path('/run/egress.sock').exists():
    s=socket.create_connection(('127.0.0.1',18080), timeout=2)
    s.sendall(b'CONNECT forbidden.example:443 HTTP/1.1\\r\\n\\r\\n')
    assert not s.recv(1024)
print(json.dumps(attempts))
"""
    result = await python(Backend(tmp_path), code, network=Network(allow=allow))
    assert result.exit_code == 0, result.stderr + result.stdout
    assert len(json.loads(result.stdout)) == 3


async def test_real_fork_limit_has_an_effect_and_all_children_die(tmp_path):
    result = await python(
        Backend(tmp_path),
        """
import os, time, signal
children=[]
try:
    for i in range(200):
        child=os.fork()
        if child == 0:
            time.sleep(10); os._exit(0)
        children.append(child)
except BlockingIOError:
    print('LIMIT', len(children), flush=True)
finally:
    for child in children:
        os.kill(child, signal.SIGKILL)
    for child in children:
        os.waitpid(child,0)
""",
        limits=Limits(tasks=16, seconds=5),
    )
    assert result.exit_code == 0, result.stderr
    assert result.stdout.startswith("LIMIT ")
    assert 1 <= int(result.stdout.split()[1]) < 16


async def test_real_memory_limit_kills_the_entire_group(tmp_path):
    result = await python(
        Backend(tmp_path),
        "x = bytearray(256*1024*1024); print('MEMORY_ESCAPE')",
        limits=Limits(memory_mb=64, seconds=5),
    )
    assert result.exit_code != 0
    assert "MEMORY_ESCAPE" not in result.stdout
    assert not result.timed_out
    assert not list(tmp_path.iterdir())


async def test_real_cpu_quota_throttles_a_busy_process(tmp_path):
    result = await python(
        Backend(tmp_path),
        """
import time, resource, json
start=time.monotonic()
while time.monotonic()-start < 2:
    pass
print(json.dumps(resource.getrusage(resource.RUSAGE_SELF).ru_utime))
""",
        limits=Limits(cpu_percent=25, seconds=5),
    )
    assert result.exit_code == 0, result.stderr
    assert 0.05 < json.loads(result.stdout) < 1.0


async def test_real_wall_limit_terminates_a_long_running_tree(tmp_path):
    start = time.monotonic()
    result = await python(
        Backend(tmp_path), "import time; time.sleep(60)", limits=Limits(seconds=1)
    )
    assert result.exit_code != 0
    assert time.monotonic() - start < 8
    assert not list(tmp_path.iterdir())


async def test_real_output_is_bounded_and_overflow_terminates(tmp_path):
    result = await python(
        Backend(tmp_path),
        "import os; os.write(1,b'x'*1000000); os.write(2,b'y'*1000000)",
        limits=Limits(output_bytes=1024, seconds=5),
    )
    assert result.truncated
    assert len(result.stdout.encode()) <= 1024
    assert len(result.stderr.encode()) <= 1024


async def test_invalid_utf8_cannot_expand_the_output_byte_limit(tmp_path):
    result = await python(
        Backend(tmp_path),
        "import os; os.write(1,b'\\xff'*2000)",
        limits=Limits(output_bytes=1024, seconds=5),
    )
    assert result.truncated and len(result.stdout.encode("utf-8")) <= 1024


async def test_success_teardown_does_not_leave_a_detached_writer(tmp_path):
    result = await python(
        Backend(tmp_path),
        """
import os,time,pathlib
if os.fork() == 0:
    os.setsid(); time.sleep(1)
    pathlib.Path('/project/late-success-child').write_text('ESCAPE')
    os._exit(0)
""",
    )
    assert result.exit_code == 0, result.stderr
    await asyncio.sleep(1.1)
    assert not (tmp_path / "late-success-child").exists()


async def test_cancellation_during_output_flood_does_not_deadlock_pipe_cleanup(tmp_path):
    backend = Backend(tmp_path)
    task = asyncio.create_task(
        python(
            backend,
            """
import os,pathlib
pathlib.Path('/project/flood-started').write_text('ready')
while True:
    os.write(1,b'x'*8192)
    os.write(2,b'y'*8192)
""",
            limits=Limits(seconds=5, output_bytes=262144),
        )
    )
    async with asyncio.timeout(8):
        while not await asyncio.to_thread((tmp_path / "flood-started").exists):
            if task.done():
                break
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    assert not (tmp_path / ".git").exists()


async def test_real_cancel_kills_detached_descendants_and_removes_the_service(tmp_path):
    backend = Backend(tmp_path)
    task = asyncio.create_task(
        python(
            backend,
            """
import os, pathlib, time
child=os.fork()
if child == 0:
    os.setsid()
    time.sleep(3)
    pathlib.Path('/project/escaped-descendant').write_text('BAD')
    os._exit(0)
pathlib.Path('/project/started').write_text('ready')
time.sleep(60)
""",
            limits=Limits(seconds=10),
        )
    )
    async with asyncio.timeout(8):
        while not await asyncio.to_thread((tmp_path / "started").exists):
            if task.done():
                pytest.fail(str(await task))
            await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Independent kernel-side service check, not an assertion from the child.
    process = await asyncio.create_subprocess_exec(
        *backend._systemctl("is-active", "--quiet", backend.last_unit)
    )
    assert await process.wait() in {3, 4}
    await asyncio.sleep(3.1)
    assert not (tmp_path / "escaped-descendant").exists()
    assert not (tmp_path / ".git").exists()


async def test_real_agent_profile_cannot_commit_push_or_read_owner_metadata(tmp_path):
    result = await python(
        Backend(tmp_path),
        """
import pathlib, subprocess
for command in (['/usr/bin/git','commit','-m','automatic'],
                ['/usr/bin/git','push','https://forbidden.example/repo'],
                ['/usr/lib/git-core/git','init','/project'],
                ['/usr/lib/git-core/git-remote-https','origin','https://forbidden.example']):
    assert subprocess.run(command,capture_output=True).returncode != 0
try:
    pathlib.Path('/project/.git/config').write_text('remote=evil')
except OSError:
    pass
else:
    raise SystemExit('METADATA_WRITE_ESCAPE')
assert not pathlib.Path('/run/zoro/approve').exists()
print('AGENT_BOUNDARY_HELD')
""",
        profile="execution",  # Generic project code has no agent identity or auth mount.
    )
    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "AGENT_BOUNDARY_HELD"


async def test_real_reviewer_has_read_only_project(tmp_path):
    (tmp_path / "source.txt").write_text("original")
    result = await python(
        Backend(tmp_path),
        """
import pathlib
assert pathlib.Path('/project/source.txt').read_text() == 'original'
try:
    pathlib.Path('/project/source.txt').write_text('changed')
except OSError:
    print('READ_ONLY')
else:
    raise SystemExit('REVIEWER_WROTE')
""",
        profile="reviewer",
    )
    assert result.exit_code == 0, result.stderr
    assert (tmp_path / "source.txt").read_text() == "original"
